import secrets

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Security, SignInEvent


class Command(BaseCommand):
    help = ("Platform operator: give an account a new temporary password (to be changed at sign-in) and forget its "
            "authenticator app. For accounts a hospital admin cannot reset (several hospitals, superusers).")

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, username, **options):
        user = get_user_model().objects.filter(username=username).first()
        if user is None:
            raise CommandError(f"No account {username!r}.")
        password = secrets.token_urlsafe(12)
        with transaction.atomic():
            user.set_password(password)
            user.save(update_fields=["password"])
            Security.objects.update_or_create(user=user, defaults={
                "must_change_password": True, "totp_secret": "", "totp_confirmed_at": None})
            SignInEvent.record(None, SignInEvent.Action.RESET, user=user)
        self.stdout.write(f"Sign-in reset for {user.username}. Temporary password (shown once): {password}")
