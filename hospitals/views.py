import secrets
from datetime import date, datetime, time, timedelta
from functools import reduce
from operator import or_

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import CharField, Q
from django.db.models.functions import Cast
from django.utils import timezone
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from .forms import HospitalSettingsForm, StaffAddForm, StaffUpdateForm
from .middleware import SESSION_KEY
from .models import AuditEvent, Membership
from .permissions import require_perm


# Every audited object type that belongs to one patient, with the lookup(s) from it to the patient.
# A new audited model holding patient data should be added here, or the MRN filter will miss it.
PATIENT_LINKS = {
    "patients.patient": ("pk",),
    "patients.allergy": ("patient",),
    "opd.visit": ("patient",),
    "opd.prescription": ("visit__patient",),
    "opd.prescriptionitem": ("prescription__visit__patient",),
    "ipd.admission": ("patient",),
    "ipd.medicationorder": ("admission__patient",),
    "ipd.medicationadministration": ("order__admission__patient",),
    "lab.laborder": ("patient",),
    "lab.laborderitem": ("order__patient",),
    "pharmacy.stockmovement": ("prescription_item__prescription__visit__patient", "medication_order__admission__patient"),
    "billing.charge": ("patient",),
    "billing.payment": ("patient",),
    "billing.invoice": ("patient",),
}


def patient_events(patient):
    """Q for audit events on any record of `patient`; one SQL subquery per object type."""
    q = Q()
    for label, paths in PATIENT_LINKS.items():
        owned = apps.get_model(label).objects.filter(reduce(or_, (Q(**{p: patient.pk}) for p in paths)))
        q |= Q(object_type=label, object_id__in=owned.annotate(key=Cast("pk", CharField())).values("key"))
    return q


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
    AuditEvent.record(request, "staff.update", membership, AuditEvent.form_changes(form))
    return redirect("staff_list")


@require_perm("hospital.settings")
@require_http_methods(["GET", "POST"])
def hospital_settings(request):
    """The current hospital's own settings (currency, allergy re-check window)."""
    from billing.models import Charge

    hospital = request.hospital
    locked = Charge.objects.filter(hospital=hospital).exists()
    form = HospitalSettingsForm(request.POST or None, instance=hospital, currency_locked=locked)
    if form.is_bound and form.is_valid():
        if form.has_changed():
            form.save()
            AuditEvent.record(request, "hospital.settings.update", hospital, AuditEvent.form_changes(form))
        return redirect("hospital_settings")
    return render(request, "hospitals/settings.html", {"form": form})


@require_perm("audit.view")
def audit_log(request):
    """The current hospital's audit trail, newest first. Filters: patient MRN (every audited record
    of that patient, see PATIENT_LINKS), username, action prefix, local date range."""
    from patients.models import Patient

    params = {k: request.GET.get(k, "").strip() for k in ("mrn", "user", "action", "from", "to")}
    events = AuditEvent.objects.filter(hospital=request.hospital).select_related("actor").order_by("-at", "-pk")
    try:
        if params["from"]:
            start = timezone.make_aware(datetime.combine(date.fromisoformat(params["from"]), time.min))
            events = events.filter(at__gte=start)
        if params["to"]:
            end = timezone.make_aware(datetime.combine(date.fromisoformat(params["to"]) + timedelta(days=1), time.min))
            events = events.filter(at__lt=end)
    except ValueError:
        return HttpResponseBadRequest("Invalid date.")
    if params["user"]:
        events = events.filter(actor__username=params["user"])
    if params["action"]:
        events = events.filter(action__startswith=params["action"])
    patient = None
    if params["mrn"]:
        patient = Patient.objects.filter(hospital=request.hospital, mrn__iexact=params["mrn"]).first()
        if patient is None:
            events = events.none()
        else:
            events = events.filter(patient_events(patient))
    # Recorded before paginating: the count is taken now but the rows are read at render, so an
    # event written in between pushed the oldest matching row off the last page.
    AuditEvent.record(request, "audit.view", request.hospital)
    page = Paginator(events, 100).get_page(request.GET.get("page"))
    return render(request, "hospitals/audit.html", {"page": page, "params": params, "patient": patient})
