from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm

from .models import SignInEvent


class ThrottledAuthenticationForm(AuthenticationForm):
    """The sign-in form, refused before the password is checked once a username or an address has failed
    too often in the lockout window (LOGIN_LOCKOUT_*), so passwords cannot be guessed at speed."""

    error_messages = {
        **AuthenticationForm.error_messages,
        "locked": "Too many failed sign-ins. Wait %(minutes)s minutes and try again, or ask your hospital admin.",
    }

    def clean(self):
        username = (self.cleaned_data.get("username") or "").strip()
        ip = self.request.META.get("REMOTE_ADDR") if self.request else None
        limit = settings.LOGIN_LOCKOUT_ATTEMPTS
        if (username and (SignInEvent.recent_failures(username=username) >= limit
                          or SignInEvent.two_factor_failures(username) >= limit)) or (
                ip and SignInEvent.recent_failures(ip=ip) >= settings.LOGIN_LOCKOUT_IP_ATTEMPTS):
            SignInEvent.record(self.request, SignInEvent.Action.LOCKED, username=username)
            raise forms.ValidationError(self.error_messages["locked"], code="locked",
                                        params={"minutes": settings.LOGIN_LOCKOUT_MINUTES})
        return super().clean()


class CodeForm(forms.Form):
    code = forms.CharField(label="6-digit code from your authenticator app", max_length=10,
                           widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric", "autofocus": True}))
