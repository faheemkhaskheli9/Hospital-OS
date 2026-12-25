from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


class SignInEvent(models.Model):
    """Platform-wide log of sign-ins, failures, lockouts and second-factor checks (not tied to a hospital:
    a sign-in happens before one is chosen). Append-only. Read by the platform operator in /admin/."""

    class Action(models.TextChoices):
        LOGIN = "login", "Signed in"
        FAILED = "login_failed", "Wrong username or password"
        LOCKED = "locked_out", "Refused: too many failures"
        TWO_FACTOR_OK = "2fa_ok", "Second factor accepted"
        TWO_FACTOR_FAILED = "2fa_failed", "Wrong second-factor code"
        TWO_FACTOR_SETUP = "2fa_setup", "Authenticator app set up"
        PASSWORD_CHANGE = "password_change", "Changed own password"
        RESET = "sign_in_reset", "Password and authenticator reset"

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    username = models.CharField(max_length=150, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    action = models.CharField(max_length=20, choices=Action.choices)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-at"]
        indexes = [models.Index(fields=["ip", "at"])]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Sign-in events are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Sign-in events are append-only.")

    @classmethod
    def record(cls, request, action, username="", user=None):
        ip = request.META.get("REMOTE_ADDR") if request is not None else None
        return cls.objects.create(action=action, username=(username or getattr(user, "username", ""))[:150],
                                  user=user, ip=ip or None)

    @classmethod
    def two_factor_failures(cls, username):
        return cls.recent_failures(username=username, actions=(cls.Action.TWO_FACTOR_FAILED,), reset_by=cls.Action.TWO_FACTOR_OK)

    @classmethod
    def recent_failures(cls, username="", ip=None, actions=(Action.FAILED,), reset_by=Action.LOGIN):
        """Failures in the lockout window since that username's last `reset_by` event: a password sign-in for
        password failures, a passed second factor for wrong codes (a new password sign-in must not reset those)."""
        since = timezone.now() - timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
        events = cls.objects.filter(at__gte=since)
        if username:
            last_ok = events.filter(username__iexact=username, action=reset_by).order_by("-at").values_list("at", flat=True).first()
            failures = events.filter(username__iexact=username, action__in=actions)
            return failures.filter(at__gt=last_ok).count() if last_ok else failures.count()
        return events.filter(ip=ip, action__in=actions).count()


class Security(models.Model):
    """Per-account sign-in state: a pending forced password change and the authenticator app secret."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="security")
    must_change_password = models.BooleanField(default=False)
    totp_secret = models.CharField(max_length=64, blank=True)
    totp_confirmed_at = models.DateTimeField(null=True, blank=True)
    totp_last_step = models.BigIntegerField(default=0)  # a code is accepted once

    @classmethod
    def of(cls, user):
        return cls.objects.get_or_create(user=user)[0]
