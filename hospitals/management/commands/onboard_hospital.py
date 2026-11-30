import secrets

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Security
from hospitals.models import AuditEvent, Hospital, Membership


class Command(BaseCommand):
    help = "Create a hospital (tenant) and its first admin in one step."

    def add_arguments(self, parser):
        parser.add_argument("name")
        parser.add_argument("mrn_prefix", help="Upper-case letters/digits, unique across hospitals, e.g. CGH.")
        parser.add_argument("admin_username")
        parser.add_argument("--currency", default="PKR")

    def handle(self, name, mrn_prefix, admin_username, currency, **options):
        hospital = Hospital(name=name.strip(), mrn_prefix=mrn_prefix.strip().upper(), currency=currency.strip().upper())
        User = get_user_model()
        try:
            hospital.full_clean()
            User.username_validator(admin_username)
        except ValidationError as e:
            raise CommandError("; ".join(e.messages))
        password = None
        with transaction.atomic():
            hospital.save()
            user = User.objects.filter(username=admin_username).first()
            if user is None:
                # no email yet: the operator hands the password over; it must be changed at first sign-in
                password = secrets.token_urlsafe(12)
                user = User.objects.create_user(admin_username, password=password)
                Security.objects.create(user=user, must_change_password=True)
            membership = Membership.objects.create(user=user, hospital=hospital, role=Membership.Role.ADMIN)
            AuditEvent.objects.create(
                hospital=hospital, actor=None, action="hospital.onboard",
                object_type=membership._meta.label_lower, object_id=str(membership.pk),
            )
        self.stdout.write(f"Hospital {hospital.name} (MRN prefix {hospital.mrn_prefix}) created; admin: {user.username}")
        if password:
            self.stdout.write(f"Temporary password (shown once): {password}")
        else:
            self.stdout.write("Existing account joined as admin; password unchanged.")
