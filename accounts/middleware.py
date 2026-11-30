from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse

from .models import Security
from .signals import TWO_FACTOR_SESSION_KEY


def requires_two_factor(user):
    """Superusers and anyone with an active membership in a role listed in TWO_FACTOR_ROLES."""
    roles = settings.TWO_FACTOR_ROLES
    if not roles:
        return False
    return user.is_superuser or user.memberships.filter(is_active=True, role__in=roles).exists()


class AccountSecurityMiddleware:
    """After sign-in: the second factor for roles that need it, then a pending forced password change.
    Until both are done, only those pages, sign-out and the health check answer."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not self._exempt(request.path):
            if not request.session.get(TWO_FACTOR_SESSION_KEY) and requires_two_factor(user):
                return redirect(f"{reverse('two_factor')}?next={request.get_full_path()}")
            security = Security.objects.filter(user=user).first()
            if security and security.must_change_password and request.path != reverse("password_change"):
                return redirect("password_change")
        return self.get_response(request)

    @staticmethod
    def _exempt(path):
        exempt = (reverse("two_factor"), reverse("logout"), reverse("healthz"), settings.STATIC_URL if settings.STATIC_URL.startswith("/") else f"/{settings.STATIC_URL}")
        return path.startswith(exempt)
