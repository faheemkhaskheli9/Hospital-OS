from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver

from .models import SignInEvent

TWO_FACTOR_SESSION_KEY = "two_factor_ok"


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    if request is not None:
        request.session.pop(TWO_FACTOR_SESSION_KEY, None)  # every sign-in proves the second factor again
    SignInEvent.record(request, SignInEvent.Action.LOGIN, user=user)


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    SignInEvent.record(request, SignInEvent.Action.FAILED, username=credentials.get("username", ""))
