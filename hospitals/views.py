import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from .forms import StaffAddForm, StaffUpdateForm
from .middleware import SESSION_KEY
from .models import AuditEvent, Membership
from .permissions import require_perm


@login_required
def home(request):
    if request.hospital is None:
        return redirect("choose_hospital")
    return redirect("patient_list")


@login_required
@require_http_methods(["GET", "POST"])
def choose_hospital(request):
    memberships = Membership.objects.select_related("hospital").filter(
        user=request.user, is_active=True, hospital__is_active=True,
    ).order_by("hospital__name")
    if request.method == "POST":
        membership = memberships.filter(hospital_id=request.POST.get("hospital")).first()
        if membership is None:
            raise Http404
        request.session[SESSION_KEY] = membership.hospital_id
        return redirect("home")
    return render(request, "hospitals/choose.html", {"memberships": memberships})


@require_perm("staff.manage")
@require_http_methods(["GET", "POST"])
def staff_list(request):
    """Staff of the current hospital. POST adds someone by username; an unknown username
    becomes a new account whose temporary password is shown once, here."""
    form = StaffAddForm(request.POST or None)
    temp_password = None
    if form.is_bound and form.is_valid():
        username, role = form.cleaned_data["username"], form.cleaned_data["role"]
        with transaction.atomic():
            user = get_user_model().objects.filter(username=username).first()
            if user is None:
                # ponytail: no email yet, so the admin hands this over; add forced change / reset links with email
                temp_password = secrets.token_urlsafe(12)
                user = get_user_model().objects.create_user(username, password=temp_password)
            membership, created = Membership.objects.get_or_create(
                user=user, hospital=request.hospital, defaults={"role": role},
            )
            if created:
                AuditEvent.record(request, "staff.add", membership)
                form = StaffAddForm()
            else:
                form.add_error("username", "Already on staff here; change their role in the table.")
    memberships = request.hospital.memberships.select_related("user").order_by("-is_active", "user__username")
    return render(request, "hospitals/staff.html", {
        "form": form, "memberships": memberships, "temp_password": temp_password,
        "roles": Membership.Role.choices,
    })


@require_perm("staff.manage")
@require_POST
def staff_update(request, pk):
    membership = get_object_or_404(Membership, pk=pk, hospital=request.hospital)
    if membership.user_id == request.user.pk:
        raise PermissionDenied  # an admin cannot demote or deactivate themselves into a lockout
    form = StaffUpdateForm(request.POST, instance=membership)
    if not form.is_valid():
        return HttpResponseBadRequest("Invalid role.")
    form.save()
    AuditEvent.record(request, "staff.update", membership)
    return redirect("staff_list")
