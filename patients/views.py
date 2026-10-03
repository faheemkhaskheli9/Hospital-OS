from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm

from .forms import PatientForm
from .models import Patient


@require_perm("patient.view")
def patient_list(request):
    patients = Patient.objects.filter(hospital=request.hospital)
    q = request.GET.get("q", "").strip()
    if q:
        patients = patients.filter(
            Q(full_name__icontains=q) | Q(mrn__iexact=q) | Q(phone__icontains=q) | Q(cnic=q)
        )
    page = Paginator(patients, 25).get_page(request.GET.get("page"))
    return render(request, "patients/list.html", {
        "page": page, "q": q, "can_register": has_perm(request.membership, "patient.register"),
    })


@require_perm("patient.register")
def patient_register(request):
    form = PatientForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            patient = form.save(commit=False)
            patient.hospital = request.hospital
            patient.registered_by = request.user
            patient.mrn = request.hospital.allocate_mrn()
            patient.save()
            AuditEvent.record(request, "patient.register", patient)
        return redirect("patient_detail", pk=patient.pk)
    return render(request, "patients/form.html", {"form": form})


@require_perm("patient.view")
def patient_detail(request, pk):
    patient = get_object_or_404(Patient, pk=pk, hospital=request.hospital)
    AuditEvent.record(request, "patient.view", patient)
    return render(request, "patients/detail.html", {"patient": patient})
