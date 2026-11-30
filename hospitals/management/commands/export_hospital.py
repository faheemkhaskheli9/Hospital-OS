import json
from collections import Counter

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from hospitals.middleware import set_db_hospital
from hospitals.models import AuditEvent, Hospital, Membership

# Tenant tables without a hospital_id column, reached through their parent.
CHILDREN = {
    "opd.prescriptionitem": "prescription__hospital",
    "lab.laborderitem": "order__hospital",
    "lab.labresultamendment": "item__order__hospital",
}
# Platform-wide apps: their rows are not one hospital's (sign-in log, per-account security state).
PLATFORM_APPS = {"accounts"}
# Staff accounts go out without password hashes or platform-level flags.
USER_FIELDS = ("username", "first_name", "last_name", "email", "is_active", "date_joined")


def tenant_querysets(hospital):
    """(label, queryset) for every row that belongs to `hospital`, parents before children.
    A project model that is neither a tenant table nor in CHILDREN stops the export, so a new
    model can never be left out silently."""
    yield "hospitals.hospital", Hospital.objects.filter(pk=hospital.pk)
    for app in apps.get_app_configs():
        if app.name.startswith("django.") or app.label in PLATFORM_APPS:
            continue
        for model in app.get_models():
            label = model._meta.label_lower
            if model is Hospital:
                continue
            if any(f.name == "hospital" and f.is_relation for f in model._meta.fields):
                yield label, model.objects.filter(hospital=hospital).order_by("pk")
            elif label in CHILDREN:
                yield label, model.objects.filter(**{CHILDREN[label]: hospital}).order_by("pk")
            else:
                raise CommandError(f"{label} has no hospital column and no entry in CHILDREN; add one before exporting.")


class Command(BaseCommand):
    help = "Export one hospital's data (offboarding) as Django-serialized JSON. Read-only apart from one audit event."

    def add_arguments(self, parser):
        parser.add_argument("mrn_prefix", help="The hospital's MRN prefix, e.g. CGH.")
        parser.add_argument("output", help="File to create; an existing file is never overwritten.")

    def handle(self, mrn_prefix, output, **options):
        hospital = Hospital.objects.filter(mrn_prefix=mrn_prefix.strip().upper()).first()
        if hospital is None:
            raise CommandError(f"No hospital with MRN prefix {mrn_prefix!r}.")
        set_db_hospital(hospital.pk)  # second guard: PostgreSQL row-level security shows this hospital only
        try:
            users = get_user_model().objects.filter(pk__in=Membership.objects.filter(hospital=hospital).values("user")).order_by("pk")
            rows = serializers.serialize("python", users, fields=USER_FIELDS)
            # ponytail: whole export held in memory; stream per table if a hospital outgrows the server's RAM
            for _, queryset in tenant_querysets(hospital):
                rows += serializers.serialize("python", queryset)
        finally:
            set_db_hospital("")
        try:
            with open(output, "x", encoding="utf-8", newline="\n") as f:
                json.dump(rows, f, cls=DjangoJSONEncoder, ensure_ascii=False, indent=1)
        except FileExistsError:
            raise CommandError(f"{output} already exists; choose a new file name.")
        AuditEvent.objects.create(hospital=hospital, actor=None, action="hospital.export",
                                  object_type=hospital._meta.label_lower, object_id=str(hospital.pk))
        counts = Counter(row["model"] for row in rows)
        self.stdout.write(f"Exported {hospital.name} (MRN prefix {hospital.mrn_prefix}) to {output}: {len(rows)} rows")
        for label, n in sorted(counts.items()):
            self.stdout.write(f"  {label}: {n}")
