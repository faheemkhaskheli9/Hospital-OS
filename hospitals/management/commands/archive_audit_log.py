import gzip
import io
import os
from datetime import timedelta

from django.conf import settings
from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from hospitals.models import AuditEvent, Hospital

# Below a year an archive run would remove events a hospital still asks about day to day.
MIN_RETENTION_DAYS = 365


class Command(BaseCommand):
    help = ("Move audit events older than the retention period (AUDIT_RETENTION_DAYS) to a gzipped JSON-lines "
            "fixture, then delete them from the database. Never overwrites a file.")

    def add_arguments(self, parser):
        parser.add_argument("output", help="File to create, e.g. audit-2026-10-24.jsonl.gz; an existing file is never overwritten.")
        parser.add_argument("--days", type=int, default=settings.AUDIT_RETENTION_DAYS,
                            help=f"Keep this many days online (default AUDIT_RETENTION_DAYS, minimum {MIN_RETENTION_DAYS}).")

    def handle(self, output, days, **options):
        if days < MIN_RETENTION_DAYS:
            raise CommandError(f"--days must be at least {MIN_RETENTION_DAYS}.")
        cutoff = timezone.now() - timedelta(days=days)
        old = AuditEvent.objects.filter(at__lt=cutoff)
        with transaction.atomic():
            per_hospital = dict(old.values_list("hospital").annotate(n=Count("pk")).order_by())
            total = sum(per_hospital.values())
            if not total:
                self.stdout.write(f"No audit events before {cutoff:%Y-%m-%d %H:%M %Z}; nothing archived.")
                return
            try:
                raw = open(output, "xb")
            except FileExistsError:
                raise CommandError(f"{output} already exists; choose a new file name.")
            try:
                with raw:
                    with gzip.GzipFile(fileobj=raw, mode="wb") as gz, io.TextIOWrapper(gz, encoding="utf-8", newline="\n") as f:
                        serializers.serialize("jsonl", old.order_by("pk").iterator(chunk_size=2000), stream=f)
                    raw.flush()
                    os.fsync(raw.fileno())  # on disk before the rows are deleted
                # Queryset delete: the model's delete() guard is for app code; archiving is the one sanctioned removal.
                deleted, _ = old.delete()
                if deleted != total:
                    raise CommandError(f"Wrote {total} events but {deleted} matched the delete; nothing was deleted.")
            except BaseException:
                os.remove(output)
                raise
            for hospital in Hospital.objects.filter(pk__in=per_hospital):
                AuditEvent.objects.create(hospital=hospital, actor=None, action="audit.archive",
                                          object_type=hospital._meta.label_lower, object_id=str(hospital.pk))
        self.stdout.write(f"Archived {total} audit events before {cutoff:%Y-%m-%d %H:%M %Z} to {output}")
        for hospital in Hospital.objects.filter(pk__in=per_hospital).order_by("mrn_prefix"):
            self.stdout.write(f"  {hospital.mrn_prefix}: {per_hospital[hospital.pk]}")
