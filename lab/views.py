from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from hospitals.models import AuditEvent
from hospitals.permissions import require_perm

from .forms import LabTestForm
from .models import LabTest


@require_perm("lab.setup")
@require_http_methods(["GET", "POST"])
def setup(request):
    """The current hospital's test catalogue and a form to add a test."""
    form = LabTestForm(request.POST or None, hospital=request.hospital)
    if form.is_bound and form.is_valid():
        test = form.save(commit=False)
        test.hospital = request.hospital
        test.save()
        AuditEvent.record(request, "lab.test.add", test)
        return redirect("lab_setup")
    return render(request, "lab/setup.html", {"form": form, "tests": LabTest.objects.filter(hospital=request.hospital)})


@require_perm("lab.setup")
@require_http_methods(["GET", "POST"])
def test_edit(request, pk):
    """Fix a test's name, unit or reference range. Results will copy the range they were read against,
    so editing here never changes a report already issued."""
    test = get_object_or_404(LabTest, pk=pk, hospital=request.hospital)
    form = LabTestForm(request.POST or None, instance=test, hospital=request.hospital)
    if form.is_bound and form.is_valid():
        form.save()
        AuditEvent.record(request, "lab.test.update", test)
        return redirect("lab_setup")
    return render(request, "lab/test_edit.html", {"form": form, "test": test})


@require_perm("lab.setup")
@require_POST
def test_toggle(request, pk):
    """Deactivate or reactivate; an inactive test cannot be ordered (existing rows stay)."""
    test = get_object_or_404(LabTest, pk=pk, hospital=request.hospital)
    test.is_active = not test.is_active
    test.save(update_fields=["is_active"])
    AuditEvent.record(request, "lab.test.update", test)
    return redirect("lab_setup")
