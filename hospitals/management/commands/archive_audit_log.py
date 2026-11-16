from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from hospitals.audit_archive import MIN_RETENTION_DAYS, archive_audit_events
from hospitals.models import Hospital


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
        try:
            cutoff, per_hospital = archive_audit_events(output, days)
        except FileExistsError:
            raise CommandError(f"{output} already exists; choose a new file name.")
        except RuntimeError as e:
            raise CommandError(str(e))
        if not per_hospital:
            self.stdout.write(f"No audit events before {cutoff:%Y-%m-%d %H:%M %Z}; nothing archived.")
            return
        self.stdout.write(f"Archived {sum(per_hospital.values())} audit events before {cutoff:%Y-%m-%d %H:%M %Z} to {output}")
        for hospital in Hospital.objects.filter(pk__in=per_hospital).order_by("mrn_prefix"):
            self.stdout.write(f"  {hospital.mrn_prefix}: {per_hospital[hospital.pk]}")
