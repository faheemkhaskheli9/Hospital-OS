import os
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Count
from django.utils import timezone

from accounts.models import SignInEvent
from billing.models import TillClose
from hospitals.models import AuditEvent, Hospital
from lab.models import UNACKNOWLEDGED_CRITICAL, LabOrderItem, LabResultAmendment


class Command(BaseCommand):
    help = ("Morning check for the operator (daily during the pilot's hypercare, weekly after): last backup, sign-in "
            "lockouts, unacknowledged critical results, unread amended results, till differences awaiting sign-off "
            "and activity per hospital. Exits 1 when something needs action.")

    def add_arguments(self, parser):
        parser.add_argument("--backup-dir", default=os.environ.get("BACKUP_DIR", ""),
                            help="Where deploy/backup.sh writes dumps; the newest must be under 26 hours old.")
        parser.add_argument("--hours", type=int, default=24, help="Look-back window for activity and sign-ins.")

    def handle(self, backup_dir, hours, **options):
        now = timezone.now()
        since = now - timedelta(hours=hours)
        problems = []

        if backup_dir:
            dumps = [os.path.join(backup_dir, f) for f in os.listdir(backup_dir) if f.endswith(".dump")] if os.path.isdir(backup_dir) else []
            if not dumps:
                problems.append(f"no backup in {backup_dir}")
            else:
                newest = max(dumps, key=os.path.getmtime)
                age = (time.time() - os.path.getmtime(newest)) / 3600
                self.stdout.write(f"Backup: {os.path.basename(newest)}, {age:.0f} h old, {os.path.getsize(newest) // 1024} kB")
                if age > 26:
                    problems.append(f"newest backup is {age:.0f} hours old")
        else:
            self.stdout.write("Backup: not checked (pass --backup-dir)")

        lockouts = SignInEvent.objects.filter(at__gte=since, action=SignInEvent.Action.LOCKED)
        failures = SignInEvent.objects.filter(at__gte=since, action=SignInEvent.Action.FAILED).count()
        self.stdout.write(f"Sign-ins in the last {hours} h: {SignInEvent.objects.filter(at__gte=since, action=SignInEvent.Action.LOGIN).count()} ok, "
                          f"{failures} failed, {lockouts.count()} refused while locked")
        for row in lockouts.values("username").annotate(n=Count("id")).order_by("-n")[:5]:
            self.stdout.write(f"  locked: {row['username']} ×{row['n']}")

        for hospital in Hospital.objects.filter(is_active=True).order_by("name"):
            self.stdout.write(f"\n{hospital.name} ({hospital.mrn_prefix})")
            events = AuditEvent.objects.filter(hospital=hospital, at__gte=since)
            self.stdout.write(f"  activity: {events.count()} audit events by {events.values('actor').distinct().count()} staff")
            stale = LabOrderItem.objects.filter(UNACKNOWLEDGED_CRITICAL, order__hospital=hospital, reported_at__lt=now - timedelta(hours=1))
            amended = LabResultAmendment.objects.filter(item__order__hospital=hospital, seen_at__isnull=True, amended_at__lt=now - timedelta(hours=24))
            tills = TillClose.objects.filter(hospital=hospital, needs_signoff=True, signed_off_at__isnull=True)
            for count, text in ((stale.count(), "critical results unacknowledged for over 1 hour"),
                                (amended.count(), "amended results unread for over 24 hours"),
                                (tills.count(), "till differences awaiting sign-off")):
                self.stdout.write(f"  {count} {text}")
                if count:
                    problems.append(f"{hospital.mrn_prefix}: {count} {text}")

        if problems:
            self.stdout.write(self.style.ERROR("\nNeeds action:\n- " + "\n- ".join(problems)))
            raise SystemExit(1)
        self.stdout.write(self.style.SUCCESS("\nNothing needs action."))
