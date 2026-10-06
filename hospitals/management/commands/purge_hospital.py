from collections import Counter
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from hospitals.middleware import set_db_hospital
from hospitals.models import AuditEvent, Hospital

from .export_hospital import tenant_querysets

EXPORT_MAX_AGE = timedelta(days=7)
# Kept as the tombstone: the hospital row (inactive) and its audit trail, which holds who touched
# which record but never clinical content.
KEEP = {"hospitals.hospital", "hospitals.auditevent"}


class Command(BaseCommand):
    help = ("Offboarding: delete every row of one deactivated, recently exported hospital except the "
            "hospital itself and its audit log. Without --confirm it only prints what would be deleted.")

    def add_arguments(self, parser):
        parser.add_argument("mrn_prefix", help="The hospital's MRN prefix, e.g. CGH.")
        parser.add_argument("--confirm", metavar="MRN_PREFIX", help="Type the MRN prefix again to delete for real.")

    def handle(self, mrn_prefix, confirm, **options):
        prefix = mrn_prefix.strip().upper()
        hospital = Hospital.objects.filter(mrn_prefix=prefix).first()
        if hospital is None:
            raise CommandError(f"No hospital with MRN prefix {mrn_prefix!r}.")
        if hospital.is_active:
            raise CommandError(f"{hospital.name} is still active; deactivate it (is_active) and export it first.")
        export = AuditEvent.objects.filter(hospital=hospital, action="hospital.export").order_by("-at").first()
        if export is None or export.at < timezone.now() - EXPORT_MAX_AGE:
            raise CommandError(f"No hospital.export in the last {EXPORT_MAX_AGE.days} days; run export_hospital first.")
        # ponytail: staff activity is read from the audit log; a write that records no event would slip past
        if AuditEvent.objects.filter(hospital=hospital, at__gt=export.at, actor__isnull=False).exists():
            raise CommandError("Staff worked in this hospital after the last export; export it again.")

        set_db_hospital(hospital.pk)  # second guard: PostgreSQL row-level security shows this hospital only
        try:
            targets = [(label, qs) for label, qs in tenant_querysets(hospital) if label not in KEEP]
            counts = Counter({label: qs.count() for label, qs in targets})
            if confirm is None or confirm.strip().upper() != prefix:
                self.stdout.write(f"Dry run for {hospital.name} ({prefix}); nothing deleted. Would delete {sum(counts.values())} rows:")
            else:
                with transaction.atomic():
                    # Children first. Every foreign key is PROTECT, so the ORM collector would refuse;
                    # plain deletes are safe because the constraints are checked below, before commit.
                    for label, qs in reversed(targets):
                        qs._raw_delete(qs.db)
                    connection.check_constraints()  # a row anywhere still pointing at a deleted one rolls it all back
                    AuditEvent.objects.create(hospital=hospital, actor=None, action="hospital.purge",
                                              object_type=hospital._meta.label_lower, object_id=str(hospital.pk))
                self.stdout.write(f"Purged {hospital.name} ({prefix}): {sum(counts.values())} rows deleted; "
                                  "the hospital row and its audit log are kept.")
        finally:
            set_db_hospital("")
        for label, n in sorted(counts.items()):
            if n:
                self.stdout.write(f"  {label}: {n}")
