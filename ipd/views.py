from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from billing.models import charge_bed_nights
from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm

from patients.models import Patient
from patients.views import record_nkda

from .forms import (
    AdministrationForm, AdmissionForm, AttendingForm, BedsForm, BedStatusForm, DischargeForm, MedicationOrderForm, NursingEntryForm, RoomForm,
    TransferForm, WardForm,
)
from .models import Admission, Bed, MedicationAdministration, MedicationOrder, Room, Transfer, Ward, orders_needing_allergy_review


@require_perm("ipd.setup")
@require_http_methods(["GET", "POST"])
def setup(request):
    """Wards, rooms and beds of the current hospital. Three forms on one page;
    the submit button's `form` value says which one was posted."""
    posted = request.POST.get("form")
    forms = {
        name: cls(request.POST if posted == name else None, hospital=request.hospital)
        for name, cls in (("ward", WardForm), ("room", RoomForm), ("beds", BedsForm))
    }
    form = forms.get(posted)
    if form is not None and form.is_valid():
        if posted == "beds":
            with transaction.atomic():
                for label in form.cleaned_data["labels"]:
                    bed = Bed.objects.create(hospital=request.hospital, room=form.cleaned_data["room"], label=label)
                    AuditEvent.record(request, "ipd.bed.add", bed)
        else:
            obj = form.save(commit=False)
            obj.hospital = request.hospital
            obj.save()
            AuditEvent.record(request, f"ipd.{posted}.add", obj)
        return redirect("ipd_setup")
    return render(request, "ipd/setup.html", {
        **{f"{name}_form": f for name, f in forms.items()},
        "wards": Ward.objects.filter(hospital=request.hospital).prefetch_related("rooms__beds"),
    })


@require_perm("ipd.setup")
@require_POST
def ward_toggle(request, pk):
    """Deactivate or reactivate; an inactive ward leaves the bed board and takes no new rooms or beds."""
    ward = get_object_or_404(Ward, pk=pk, hospital=request.hospital)
    if ward.is_active and Admission.objects.filter(bed__room__ward=ward, discharged_at__isnull=True).exists():
        return HttpResponseBadRequest("Patients are still admitted to this ward; transfer or discharge them first.")
    ward.is_active = not ward.is_active
    ward.save(update_fields=["is_active"])
    AuditEvent.record(request, "ipd.ward.update", ward)
    return redirect("ipd_setup")


@require_perm("ipd.board")
def board(request):
    """Every bed of the hospital's active wards, grouped by ward and room, with per-ward counts."""
    beds = Bed.objects.filter(hospital=request.hospital, room__ward__is_active=True).select_related("room__ward")
    open_stays = {
        a.bed_id: a for a in Admission.objects.filter(hospital=request.hospital, discharged_at__isnull=True).select_related("patient")
    }
    wards = {}
    for bed in beds:
        bed.admission = open_stays.get(bed.pk)
        ward = wards.setdefault(bed.room.ward, {"rooms": {}, "available": 0, "occupied": 0, "total": 0})
        ward["rooms"].setdefault(bed.room, []).append(bed)
        ward["total"] += 1
        ward["occupied"] += bed.admission is not None
        ward["available"] += bed.admission is None and bed.status == Bed.Status.AVAILABLE
    return render(request, "ipd/board.html", {
        "wards": wards,
        "can_set_status": has_perm(request.membership, "ipd.bed_status"),
        "can_view_stay": has_perm(request.membership, "consultation.view"),
        "statuses": Bed.Status.choices,
    })


@require_perm("ipd.bed_status")
@require_POST
def bed_status(request, pk):
    bed = get_object_or_404(Bed, pk=pk, hospital=request.hospital)
    form = BedStatusForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Unknown bed status.")
    if bed.admissions.filter(discharged_at__isnull=True).exists():
        return HttpResponseBadRequest("This bed is occupied; transfer or discharge the patient first.")
    if bed.status != form.cleaned_data["status"]:
        bed.status = form.cleaned_data["status"]
        bed.save(update_fields=["status"])
        AuditEvent.record(request, "ipd.bed.status", bed)
    return redirect("ipd_board")


def _lock_free_bed(bed):
    """Lock the bed row and re-check it is still free; None if someone took it meanwhile."""
    bed = Bed.objects.select_for_update().get(pk=bed.pk)
    if bed.status != Bed.Status.AVAILABLE or bed.admissions.filter(discharged_at__isnull=True).exists():
        return None
    return bed


@require_perm("ipd.admit")
@require_http_methods(["GET", "POST"])
def admit(request, patient_pk):
    patient = get_object_or_404(Patient, pk=patient_pk, hospital=request.hospital)
    open_stay = patient.admissions.filter(discharged_at__isnull=True).first()
    form = AdmissionForm(request.POST or None, hospital=request.hospital)
    if open_stay is None and form.is_bound and form.is_valid():
        try:
            with transaction.atomic():
                if _lock_free_bed(form.cleaned_data["bed"]) is None:
                    raise IntegrityError
                admission = form.save(commit=False)
                admission.hospital, admission.patient, admission.admitted_by = request.hospital, patient, request.user
                admission.save()
                AuditEvent.record(request, "ipd.admission.add", admission)
            return redirect("ipd_board")
        except IntegrityError:  # bed taken, or patient admitted, by a concurrent request
            form.add_error(None, "That bed or this patient was just admitted by someone else; check the bed board and try again.")
    return render(request, "ipd/admit.html", {"patient": patient, "form": form, "open_stay": open_stay})


def _admission(request, pk):
    return get_object_or_404(
        Admission.objects.select_related("patient", "bed__room__ward", "doctor__user", "admitted_by", "discharged_by"),
        pk=pk, hospital=request.hospital,
    )


def _covering(request, admission):
    """True when the user is not the stay's attending doctor (they discharge only as cover)."""
    return request.membership.pk != admission.doctor_id


def _render_admission(request, admission, status=200, **forms):
    """The admission page; `forms` overrides a blank form with a posted one that failed validation."""
    def can(perm):
        return admission.discharged_at is None and has_perm(request.membership, perm)

    return render(request, "ipd/admission.html", {
        "a": admission,
        "transfers": admission.transfers.select_related("from_bed__room__ward", "to_bed__room__ward", "moved_by"),
        "chart": admission.nursing_entries.select_related("recorded_by"),
        "transfer_form": TransferForm(hospital=request.hospital) if can("ipd.transfer") else None,
        "chart_form": NursingEntryForm() if can("ipd.chart") else None,
        "discharge_form": DischargeForm(covering=_covering(request, admission)) if can("ipd.discharge") else None,
        "attending_form": AttendingForm(hospital=request.hospital) if can("ipd.discharge") else None,
        "medication_orders": admission.medication_orders.select_related("medicine", "ordered_by", "stopped_by")
                                      .annotate(issued=Coalesce(Sum("dispensings__quantity"), 0) * -1)
                                      .prefetch_related("administrations__recorded_by"),
        "med_order_form": MedicationOrderForm(hospital=request.hospital, covering=_covering(request, admission))
                          if can("ipd.med_order") else None,
        "can_stop_medication": can("ipd.med_order"),
        "can_administer": can("ipd.mar"),
        "can_record_allergy": has_perm(request.membership, "allergy.record"),
        "administration_statuses": MedicationAdministration.Status.choices,
        "lab_orders": admission.lab_orders.prefetch_related("items__test", "items__amendments"),
        "lab_order_url": reverse("lab_order_admission", args=[admission.pk]) if can("lab.order") else "",
        **forms,
    }, status=status)


@require_perm("ipd.med_order")
def allergy_review(request):
    """Running orders whose patient had a matching allergy recorded after the order was written, oldest order first.
    `?mine=1` keeps the stays the user is the attending doctor of."""
    orders = orders_needing_allergy_review(request.hospital).select_related(
        "admission__patient", "admission__bed__room__ward", "admission__doctor__user", "medicine", "ordered_by",
    ).order_by("ordered_at")
    mine = request.GET.get("mine") == "1"
    if mine:
        orders = orders.filter(admission__doctor=request.membership)
    return render(request, "ipd/allergy_review.html", {"orders": orders, "mine": mine})


@require_perm("consultation.view")
def admission_detail(request, pk):
    admission = _admission(request, pk)
    AuditEvent.record(request, "ipd.admission.view", admission)
    return _render_admission(request, admission)


@require_perm("ipd.chart")
@require_POST
def admission_chart(request, pk):
    """Adds a row to the nursing chart: vitals, a note, or both."""
    admission = _admission(request, pk)
    if admission.discharged_at:
        return HttpResponseBadRequest("This patient is discharged; the chart is closed.")
    form = NursingEntryForm(request.POST)
    if not form.is_valid():
        return _render_admission(request, admission, status=400, chart_form=form)
    entry = form.save(commit=False)
    entry.hospital, entry.admission, entry.recorded_by = request.hospital, admission, request.user
    entry.save()
    AuditEvent.record(request, "ipd.nursing.add", admission)
    return redirect("admission_detail", admission.pk)


@require_perm("ipd.med_order")
@require_POST
def medication_order(request, pk):
    """A doctor orders a catalogue medicine for an open stay; nurses give doses against it. A doctor who
    is not the attending one ticks that they are covering (audited)."""
    admission = _admission(request, pk)
    covering = _covering(request, admission)
    form = MedicationOrderForm(request.POST, hospital=request.hospital, covering=covering)
    if admission.discharged_at:
        return HttpResponseBadRequest("This patient is discharged; no new medication orders.")
    if not form.is_valid():
        return _render_admission(request, admission, status=400, med_order_form=form)
    allergy_matches = admission.patient.allergy_matches(form.cleaned_data["medicine"].name)
    unrecorded = admission.patient.allergy_unrecorded_since(admission.admitted_at)
    if unrecorded and request.POST.get("record_nkda") and has_perm(request.membership, "allergy.record"):
        unrecorded = not record_nkda(request, admission.patient)
    if (allergy_matches or unrecorded) and not request.POST.get("confirm_allergy"):
        return _render_admission(request, admission, med_order_form=form, allergy_matches=allergy_matches,
                                 allergy_unrecorded=unrecorded)
    with transaction.atomic():
        locked = Admission.objects.select_for_update().get(pk=admission.pk)
        if locked.discharged_at:  # vs. a concurrent discharge
            return HttpResponseBadRequest("This patient is discharged; no new medication orders.")
        if locked.doctor_id != admission.doctor_id:
            return HttpResponseBadRequest("The attending doctor changed meanwhile; reload the stay and order again.")
        order = form.save(commit=False)
        order.hospital, order.admission, order.ordered_by = request.hospital, admission, request.user
        order.save()
        AuditEvent.record(request, "ipd.medication.order", order)
        if covering:
            AuditEvent.record(request, "ipd.medication.order_covering", order)
        if allergy_matches:
            AuditEvent.record(request, "ipd.medication.allergy_override", order)
        if unrecorded:
            AuditEvent.record(request, "ipd.medication.allergy_unrecorded", order)
    return redirect("admission_detail", admission.pk)


def _locked_active_order(request, pk):
    """The order row, locked, if it is this hospital's and still running; else an HTTP error."""
    order = get_object_or_404(MedicationOrder.objects.select_for_update(of=("self",)).select_related("admission"),
                              pk=pk, hospital=request.hospital)
    if order.stopped_at or order.admission.discharged_at:
        return order, HttpResponseBadRequest("This medication order is stopped or the patient is discharged.")
    return order, None


@require_perm("ipd.med_order")
@require_POST
def medication_stop(request, pk):
    reason = request.POST.get("reason", "").strip()
    with transaction.atomic():
        order, error = _locked_active_order(request, pk)
        if error:
            return error
        if not reason:
            return HttpResponseBadRequest("A reason is required to stop a medication order.")
        order.stopped_by, order.stopped_at, order.stop_reason = request.user, timezone.now(), reason[:200]
        order.save(update_fields=MedicationOrder.STOP_FIELDS)
        AuditEvent.record(request, "ipd.medication.stop", order)
    return redirect("admission_detail", order.admission_id)


@require_perm("ipd.mar")
@require_POST
def medication_administer(request, pk):
    """A nurse records a dose given, held or refused (one MAR line). The order row is locked so a
    dose is never recorded against an order stopped a moment earlier."""
    form = AdministrationForm(request.POST)
    with transaction.atomic():
        order, error = _locked_active_order(request, pk)
        if error:
            return error
        if not form.is_valid():
            return _render_admission(request, _admission(request, order.admission_id), status=400, administration_form=form)
        # an allergy recorded after the order was written: nobody was warned when it was ordered
        given = form.cleaned_data["status"] == MedicationAdministration.Status.GIVEN
        allergy_matches = order.new_allergy_matches() if given else []
        if allergy_matches and not request.POST.get("confirm_allergy"):
            return _render_admission(request, _admission(request, order.admission_id),
                                     mar_order=order.pk, mar_allergy_matches=allergy_matches)
        dose = form.save(commit=False)
        dose.hospital, dose.order, dose.recorded_by = request.hospital, order, request.user
        dose.save()
        AuditEvent.record(request, "ipd.medication.administer", dose)
        if allergy_matches:
            AuditEvent.record(request, "ipd.mar.allergy_override", dose)
    return redirect("admission_detail", order.admission_id)


@require_perm("ipd.transfer")
@require_POST
def admission_transfer(request, pk):
    admission = _admission(request, pk)
    form = TransferForm(request.POST, hospital=request.hospital)
    if admission.discharged_at or not form.is_valid():
        return HttpResponseBadRequest("Only an open admission can move, and only to a free bed.")
    with transaction.atomic():
        admission = Admission.objects.select_for_update().get(pk=admission.pk)
        to_bed = _lock_free_bed(form.cleaned_data["to_bed"])
        if admission.discharged_at or to_bed is None:
            return HttpResponseBadRequest("That bed was just taken, or the patient was discharged.")
        from_bed = admission.bed
        admission.bed = to_bed
        admission.save(update_fields=["bed"])
        Transfer.objects.create(hospital=request.hospital, admission=admission, from_bed=from_bed, to_bed=to_bed, moved_by=request.user)
        from_bed.status = Bed.Status.CLEANING
        from_bed.save(update_fields=["status"])
        AuditEvent.record(request, "ipd.admission.transfer", admission)
    return redirect("admission_detail", admission.pk)


@require_perm("ipd.discharge")
@require_http_methods(["POST"])
def admission_discharge(request, pk):
    admission = _admission(request, pk)
    covering = _covering(request, admission)
    form = DischargeForm(request.POST, instance=admission, covering=covering)
    if admission.discharged_at:
        return HttpResponseBadRequest("This patient is already discharged.")
    if not form.is_valid():
        return _render_admission(request, admission, status=400, discharge_form=form)
    with transaction.atomic():
        locked = Admission.objects.select_for_update().get(pk=admission.pk)
        if locked.discharged_at:
            return HttpResponseBadRequest("This patient is already discharged.")
        if locked.doctor_id != admission.doctor_id:  # attending doctor changed since the page was checked
            return HttpResponseBadRequest("The attending doctor just changed; reload the page and try again.")
        admission = form.save(commit=False)
        admission.discharged_by, admission.discharged_at = request.user, timezone.now()
        admission.allergy_status = admission.patient.allergy_status_text(since=admission.admitted_at)
        admission.save(update_fields=Admission.DISCHARGE_FIELDS)
        Bed.objects.filter(pk=admission.bed_id).update(status=Bed.Status.CLEANING)
        charge_bed_nights(admission, request.user)
        AuditEvent.record(request, "ipd.admission.discharge", admission)
        if covering:
            AuditEvent.record(request, "ipd.admission.discharge_covering", admission)
    return redirect("discharge_summary", admission.pk)


@require_perm("ipd.discharge")
@require_POST
def admission_attending(request, pk):
    """Hands an open stay to another doctor (e.g. on a rota change); audited."""
    admission = _admission(request, pk)
    form = AttendingForm(request.POST, hospital=request.hospital, instance=admission)
    if admission.discharged_at:
        return HttpResponseBadRequest("This patient is discharged; the attending doctor no longer changes.")
    if not form.is_valid():
        return _render_admission(request, _admission(request, pk), status=400, attending_form=form)
    with transaction.atomic():
        locked = Admission.objects.select_for_update().get(pk=admission.pk)
        if locked.discharged_at:
            return HttpResponseBadRequest("This patient is discharged; the attending doctor no longer changes.")
        if locked.doctor_id != form.cleaned_data["doctor"].pk:
            old = locked.doctor.user.get_username()
            locked.doctor = form.cleaned_data["doctor"]
            locked.save(update_fields=["doctor"])
            AuditEvent.record(request, "ipd.admission.attending", locked,
                              f"doctor: {old} → {locked.doctor.user.get_username()}")
    return redirect("admission_detail", admission.pk)


@require_perm("consultation.view")
def discharge_summary(request, pk):
    """Printable discharge summary (the browser's print does the rest)."""
    admission = _admission(request, pk)
    if admission.discharged_at is None:
        return HttpResponseBadRequest("The patient has not been discharged yet.")
    AuditEvent.record(request, "ipd.discharge_summary.view", admission)
    return render(request, "ipd/discharge_summary.html", {
        "a": admission,
        "transfers": admission.transfers.select_related("from_bed__room__ward", "to_bed__room__ward"),
    })
