from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from hospitals.models import AuditEvent, Membership
from hospitals.permissions import require_perm
from patients.models import Patient

from .forms import DepartmentForm, ScheduleForm, VisitForm
from .models import Department, DoctorSchedule, Visit


@require_perm("opd.book")
@require_http_methods(["GET", "POST"])
def visit_book(request, patient_pk):
    """Book an appointment or issue a walk-in token. The sitting row is locked while the token is
    allocated, so two counters cannot hand out the same number or overbook the appointment slots."""
    patient = get_object_or_404(Patient, pk=patient_pk, hospital=request.hospital)
    form = VisitForm(request.POST or None, hospital=request.hospital, patient=patient)
    if form.is_bound and form.is_valid():
        with transaction.atomic():
            schedule = DoctorSchedule.objects.select_for_update().get(pk=form.cleaned_data["schedule"].pk)
            same_day = Visit.objects.filter(schedule=schedule, date=form.cleaned_data["date"])
            booked = same_day.filter(kind=Visit.Kind.APPOINTMENT).exclude(status=Visit.Status.CANCELLED).count()
            if form.cleaned_data["kind"] == Visit.Kind.APPOINTMENT and booked >= schedule.capacity:
                form.add_error(None, f"All {schedule.capacity} appointment slots of this sitting are booked; add a walk-in on the day instead.")
            else:
                visit = form.save(commit=False)
                visit.hospital, visit.patient, visit.booked_by = request.hospital, patient, request.user
                # cancelled tokens are not reused, so a printed slip never matches two patients
                visit.token = (same_day.aggregate(n=Max("token"))["n"] or 0) + 1
                visit.save()
                AuditEvent.record(request, "opd.visit.add", visit)
                return redirect("opd_queue")
    return render(request, "opd/book.html", {"form": form, "patient": patient})


@require_perm("opd.queue")
def queue(request):
    """Today's OPD queue. A doctor sees their own sittings; other roles see every sitting."""
    visits = Visit.objects.filter(hospital=request.hospital, date=timezone.localdate()).select_related(
        "patient", "schedule__doctor__user", "schedule__department",
    )
    if request.membership.role == Membership.Role.DOCTOR:
        visits = visits.filter(schedule__doctor=request.membership)
    return render(request, "opd/queue.html", {"visits": visits, "today": timezone.localdate()})


@require_perm("opd.queue")
@require_POST
def visit_status(request, pk):
    """Mark a waiting visit seen or cancelled. Only a waiting visit changes; doctors only touch their own."""
    visit = get_object_or_404(Visit, pk=pk, hospital=request.hospital)
    new = request.POST.get("status")
    if new not in (Visit.Status.SEEN, Visit.Status.CANCELLED) or visit.status != Visit.Status.WAITING:
        return HttpResponseBadRequest("Only a waiting visit can be marked seen or cancelled.")
    if request.membership.role == Membership.Role.DOCTOR and visit.schedule.doctor_id != request.membership.pk:
        raise PermissionDenied
    visit.status = new
    visit.save(update_fields=["status"])
    AuditEvent.record(request, f"opd.visit.{new}", visit)
    return redirect("opd_queue")


@require_perm("opd.setup")
@require_http_methods(["GET", "POST"])
def setup(request):
    """Departments and weekly doctor schedules of the current hospital. Two forms on one page;
    the submit button's `form` value says which one was posted."""
    posted = request.POST.get("form")
    dept_form = DepartmentForm(request.POST if posted == "department" else None, hospital=request.hospital)
    schedule_form = ScheduleForm(request.POST if posted == "schedule" else None, hospital=request.hospital)
    form = {"department": dept_form, "schedule": schedule_form}.get(posted)
    if form is not None and form.is_valid():
        obj = form.save(commit=False)
        obj.hospital = request.hospital
        obj.save()
        AuditEvent.record(request, f"opd.{posted}.add", obj)
        return redirect("opd_setup")
    return render(request, "opd/setup.html", {
        "dept_form": dept_form,
        "schedule_form": schedule_form,
        "departments": Department.objects.filter(hospital=request.hospital),
        "schedules": DoctorSchedule.objects.filter(hospital=request.hospital).select_related("doctor__user", "department"),
    })


@require_perm("opd.setup")
@require_POST
def department_toggle(request, pk):
    """Deactivate or reactivate; deactivated departments drop out of new schedules (existing rows stay)."""
    department = get_object_or_404(Department, pk=pk, hospital=request.hospital)
    department.is_active = not department.is_active
    department.save(update_fields=["is_active"])
    AuditEvent.record(request, "opd.department.update", department)
    return redirect("opd_setup")


@require_perm("opd.setup")
@require_POST
def schedule_delete(request, pk):
    schedule = get_object_or_404(DoctorSchedule, pk=pk, hospital=request.hospital)
    if schedule.visits.exists():
        return HttpResponseBadRequest("Visits are booked on this sitting, so it cannot be removed.")
    AuditEvent.record(request, "opd.schedule.delete", schedule)
    schedule.delete()
    return redirect("opd_setup")
