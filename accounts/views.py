from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from urllib.parse import quote
from django.views.decorators.http import require_http_methods

from . import totp
from .forms import CodeForm, ThrottledAuthenticationForm
from .middleware import requires_two_factor
from .models import Security, SignInEvent
from .signals import TWO_FACTOR_SESSION_KEY

SETUP_SECRET_KEY = "two_factor_setup_secret"


class SignInView(LoginView):
    form_class = ThrottledAuthenticationForm


class OwnPasswordChangeView(PasswordChangeView):
    success_url = reverse_lazy("home")

    def form_valid(self, form):
        response = super().form_valid(form)
        Security.objects.filter(user=self.request.user).update(must_change_password=False)
        SignInEvent.record(self.request, SignInEvent.Action.PASSWORD_CHANGE, user=self.request.user)
        messages.success(self.request, "Password changed.")
        return response


def _safe_next(request):
    target = request.POST.get("next") or request.GET.get("next") or ""
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return reverse_lazy("home")


@login_required
@require_http_methods(["GET", "POST"])
def two_factor(request):
    """Set up the authenticator app (first time) or enter its current code. Too many wrong codes in the
    lockout window sign the user out."""
    if request.session.get(TWO_FACTOR_SESSION_KEY) or not requires_two_factor(request.user):
        return redirect(_safe_next(request))
    security = Security.of(request.user)
    setup = security.totp_confirmed_at is None
    if setup:
        secret = request.session.get(SETUP_SECRET_KEY) or totp.new_secret()
        request.session[SETUP_SECRET_KEY] = secret
    else:
        secret = security.totp_secret
    form = CodeForm(request.POST or None)
    if form.is_bound and form.is_valid():
        step = totp.matching_step(secret, form.cleaned_data["code"], after_step=security.totp_last_step)
        if step is None:
            SignInEvent.record(request, SignInEvent.Action.TWO_FACTOR_FAILED, user=request.user)
            if SignInEvent.two_factor_failures(request.user.username) >= settings.LOGIN_LOCKOUT_ATTEMPTS:
                logout(request)
                messages.error(request, "Too many wrong codes. Sign in again.")
                return redirect("login")
            form.add_error("code", "That code is not right. Check your phone's time and enter the current code.")
        else:
            with transaction.atomic():
                # re-read under a row lock: two requests with the same code must not both pass
                security = Security.objects.select_for_update().get(pk=security.pk)
                if step <= security.totp_last_step or (setup and security.totp_confirmed_at is not None):
                    return redirect(f"{request.path}?next={quote(request.POST.get('next', ''))}")
                security.totp_last_step = step
                if setup:
                    security.totp_secret, security.totp_confirmed_at = secret, timezone.now()
                    SignInEvent.record(request, SignInEvent.Action.TWO_FACTOR_SETUP, user=request.user)
                security.save()
            request.session.pop(SETUP_SECRET_KEY, None)
            request.session.cycle_key()
            request.session[TWO_FACTOR_SESSION_KEY] = True
            SignInEvent.record(request, SignInEvent.Action.TWO_FACTOR_OK, user=request.user)
            return redirect(_safe_next(request))
    context = {"form": form, "setup": setup, "next": request.POST.get("next") or request.GET.get("next", "")}
    if setup:
        context.update(secret=" ".join(secret[i:i + 4] for i in range(0, len(secret), 4)),
                       uri=totp.provisioning_uri(secret, request.user.get_username()))
    return render(request, "accounts/two_factor.html", context, status=400 if form.errors else 200)
