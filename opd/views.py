from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from hospitals.models import AuditEvent
from hospitals.permissions import require_perm

from .forms import DepartmentForm, ScheduleForm
from .models import Department, DoctorSchedule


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
    AuditEvent.record(request, "opd.schedule.delete", schedule)
    schedule.delete()
    return redirect("opd_setup")
