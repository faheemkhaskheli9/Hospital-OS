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
    AuditEvent.record_many(request, "patient.list", page)
    return render(request, "patients/list.html", {
        "page": page, "q": q, "can_register": has_perm(request.membership, "patient.register"),
    })


def possible_duplicates(hospital, data):
    """Patients in this hospital sharing name + DOB, phone, or CNIC with `data`."""
    # ponytail: exact match on stored values; normalise phone/name spelling if real duplicates slip past
    match = Q()
    if data.get("date_of_birth"):
        match |= Q(full_name__iexact=data["full_name"].strip(), date_of_birth=data["date_of_birth"])
    if data.get("phone"):
        match |= Q(phone=data["phone"])
    if data.get("cnic"):
        match |= Q(cnic=data["cnic"])
    if not match:
        return []
    return list(Patient.objects.filter(hospital=hospital).filter(match)[:10])


@require_perm("patient.register")
def patient_register(request):
    form = PatientForm(request.POST or None)
    duplicates = []
    if request.method == "POST" and form.is_valid():
        if not request.POST.get("confirm_new"):
            duplicates = possible_duplicates(request.hospital, form.cleaned_data)
            AuditEvent.record_many(request, "patient.duplicate_match", duplicates)
    if form.is_bound and form.is_valid() and not duplicates:
        with transaction.atomic():
            patient = form.save(commit=False)
            patient.hospital = request.hospital
            patient.registered_by = request.user
            patient.mrn = request.hospital.allocate_mrn()
            patient.save()
            AuditEvent.record(request, "patient.register", patient)
        return redirect("patient_detail", pk=patient.pk)
    return render(request, "patients/form.html", {"form": form, "duplicates": duplicates})


@require_perm("patient.view")
def patient_detail(request, pk):
    patient = get_object_or_404(Patient, pk=pk, hospital=request.hospital)
    AuditEvent.record(request, "patient.view", patient)
    return render(request, "patients/detail.html", {
        "patient": patient,
        "visits": patient.visits.select_related("schedule__doctor__user", "schedule__department").order_by("-date", "-token"),
        "can_book": has_perm(request.membership, "opd.book"),
        "can_view_notes": has_perm(request.membership, "consultation.view"),
        "admissions": patient.admissions.select_related("bed__room__ward"),
        "can_admit": has_perm(request.membership, "ipd.admit"),
        "can_bill": has_perm(request.membership, "billing.view"),
    })
