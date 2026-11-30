import re

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm
from opd.models import DoctorLeave

from .forms import AllergyForm, PatientForm
from .models import Allergy, Patient, names_match, normalize_phone

PHONE_LIKE = re.compile(r"^\+?[\d\s()-]{7,}$")


@require_perm("patient.view")
def patient_list(request):
    patients = Patient.objects.filter(hospital=request.hospital)
    q = request.GET.get("q", "").strip()
    if q:
        match = Q(full_name__icontains=q) | Q(mrn__iexact=q) | Q(phone__icontains=q) | Q(cnic=q)
        if PHONE_LIKE.match(q):  # "0300-1234567" finds the stored "03001234567"
            match |= Q(phone__contains=normalize_phone(q))
        patients = patients.filter(match)
    page = Paginator(patients, 25).get_page(request.GET.get("page"))
    AuditEvent.record_many(request, "patient.list", page)
    return render(request, "patients/list.html", {
        "page": page, "q": q, "can_register": has_perm(request.membership, "patient.register"),
    })


def possible_duplicates(hospital, data, limit=10):
    """Patients in this hospital sharing phone or CNIC with `data`, or born the same day with a name that
    matches allowing for spelling variants and initials (`names_match`: Mohammad / Muhammad, M. Ali)."""
    # phone is stored normalised (PatientForm.clean_phone, migration 0004), so exact match covers its formats
    patients = Patient.objects.filter(hospital=hospital)
    found = {}
    match = Q()
    if data.get("phone"):
        match |= Q(phone=data["phone"])
    if data.get("cnic"):
        match |= Q(cnic=data["cnic"])
    if match:
        found.update((p.pk, p) for p in patients.filter(match)[:limit])
    if data.get("date_of_birth"):
        # one birthday's patients are few (even the common 1 January), so names are compared in Python
        for p in patients.filter(date_of_birth=data["date_of_birth"]).iterator():
            if len(found) >= limit:
                break
            if names_match(p.full_name, data["full_name"]):
                found.setdefault(p.pk, p)
    return list(found.values())[:limit]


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
def patient_detail(request, pk, allergy_form=None, status=200):
    patient = get_object_or_404(Patient, pk=pk, hospital=request.hospital)
    AuditEvent.record(request, "patient.view", patient)
    can_record_allergy = has_perm(request.membership, "allergy.record")
    return render(request, "patients/detail.html", {
        "patient": patient,
        "allergies": patient.allergies.select_related("recorded_by", "removed_by"),
        "can_record_allergy": can_record_allergy,
        "allergy_form": allergy_form or (AllergyForm() if can_record_allergy else None),
        "visits": DoctorLeave.flag(patient.visits.select_related("schedule__doctor__user", "schedule__department").order_by("-date", "-token")),
        "can_book": has_perm(request.membership, "opd.book"),
        "can_view_notes": has_perm(request.membership, "consultation.view"),
        "admissions": patient.admissions.select_related("bed__room__ward"),
        "can_admit": has_perm(request.membership, "ipd.admit"),
        "can_bill": has_perm(request.membership, "billing.view"),
    }, status=status)


@require_perm("allergy.record")
@require_POST
def allergy_add(request, pk):
    patient = get_object_or_404(Patient, pk=pk, hospital=request.hospital)
    form = AllergyForm(request.POST)
    if not form.is_valid():
        return patient_detail(request, pk, allergy_form=form, status=400)
    with transaction.atomic():
        patient = Patient.objects.select_for_update().get(pk=patient.pk)
        allergy = form.save(commit=False)
        allergy.hospital, allergy.patient, allergy.recorded_by = request.hospital, patient, request.user
        allergy.save()
        if patient.nkda_at:
            patient.nkda_by = patient.nkda_at = None
            patient.save(update_fields=["nkda_by", "nkda_at"])
        AuditEvent.record(request, "patient.allergy.add", allergy)
    return redirect("patient_detail", pk=patient.pk)


@require_perm("allergy.record")
@require_POST
def allergy_none(request, pk):
    """Confirm the patient was asked and has no known allergies (NKDA)."""
    patient = get_object_or_404(Patient, pk=pk, hospital=request.hospital)
    if not record_nkda(request, patient):
        return HttpResponseBadRequest("The patient has recorded allergies; remove them first if they are wrong.")
    return redirect("patient_detail", pk=patient.pk)


def record_nkda(request, patient):
    """Records "asked: no known allergies" under the patient lock. False if the patient has an active allergy.
    Also used from the prescribing/ordering notice, so the doctor need not leave the form."""
    with transaction.atomic():
        patient = Patient.objects.select_for_update().get(pk=patient.pk)
        if patient.active_allergies.exists():
            return False
        patient.nkda_by, patient.nkda_at = request.user, timezone.now()
        patient.save(update_fields=["nkda_by", "nkda_at"])
        AuditEvent.record(request, "patient.allergy.none", patient)
    return True


@require_perm("allergy.record")
@require_POST
def allergy_remove(request, pk):
    allergy = get_object_or_404(Allergy, pk=pk, hospital=request.hospital)
    reason = request.POST.get("reason", "").strip()[:200]
    if allergy.removed_at or not reason:
        return HttpResponseBadRequest("Only a current allergy can be removed, and a reason is required.")
    allergy.removed_by, allergy.removed_at, allergy.remove_reason = request.user, timezone.now(), reason
    allergy.save(update_fields=list(Allergy.REMOVE_FIELDS))
    AuditEvent.record(request, "patient.allergy.remove", allergy)
    return redirect("patient_detail", pk=allergy.patient_id)
