from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from billing.models import Charge, cancel_charges, charge_lab_order
from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm
from ipd.models import Admission
from opd.models import Visit

from .forms import AmendForm, LabOrderForm, LabTestForm, ResultForm
from .models import UNACKNOWLEDGED_CRITICAL, LabOrder, LabOrderItem, LabResultAmendment, LabTest, unseen_amendments_for

Status = LabOrderItem.Status
RECENT_REPORT = timedelta(hours=24)  # a result this fresh usually answers the question a repeat would ask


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
    """Fix a test's name, unit or reference range. Results copy the range they were read against,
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


@require_perm("lab.order")
@require_http_methods(["GET", "POST"])
def order(request, pk, source):
    """Order tests for an OPD visit (only its sitting's doctor) or an open admission (the attending
    doctor, or another doctor who ticks that they are covering — audited)."""
    admission, covering = None, False
    if source == "visit":
        visit = get_object_or_404(Visit.objects.select_related("patient", "schedule"), pk=pk, hospital=request.hospital)
        if visit.schedule.doctor_id != request.membership.pk:
            raise PermissionDenied
        if visit.status == Visit.Status.CANCELLED:
            return HttpResponseBadRequest("This visit was cancelled.")
        link, patient, back = {"visit": visit}, visit.patient, ("consultation", visit.pk)
    else:
        admission = get_object_or_404(Admission.objects.select_related("patient"), pk=pk, hospital=request.hospital)
        if admission.discharged_at:
            return HttpResponseBadRequest("This patient is discharged.")
        link, patient, back = {"admission": admission}, admission.patient, ("admission_detail", admission.pk)
        covering = request.membership.pk != admission.doctor_id
    form = LabOrderForm(request.POST or None, hospital=request.hospital, covering=covering)
    duplicates = []
    if form.is_bound and form.is_valid():
        # The same test still open for this patient (from OPD or IPD), or reported within the last
        # RECENT_REPORT: warn and confirm, since a repeat is sometimes intended but usually a second
        # sample and a second charge by mistake.
        duplicates = list(LabOrderItem.objects.filter(
            Q(status__in=LabOrderItem.OPEN) | Q(status=Status.REPORTED, reported_at__gte=timezone.now() - RECENT_REPORT),
            order__patient=patient, test__in=form.cleaned_data["tests"],
        ).select_related("test", "order__ordered_by"))
        if not duplicates or request.POST.get("confirm_duplicate"):
            with transaction.atomic():
                if admission:  # vs. a concurrent discharge or handover since the checks above
                    locked = Admission.objects.select_for_update().get(pk=admission.pk)
                    if locked.discharged_at:
                        return HttpResponseBadRequest("This patient is discharged.")
                    if locked.doctor_id != admission.doctor_id:
                        return HttpResponseBadRequest("The attending doctor changed meanwhile; reload the stay and order again.")
                lab_order = LabOrder.objects.create(hospital=request.hospital, patient=patient, ordered_by=request.user,
                                                    clinical_note=form.cleaned_data["clinical_note"], **link)
                LabOrderItem.objects.bulk_create(LabOrderItem(order=lab_order, test=t) for t in form.cleaned_data["tests"])
                charge_lab_order(lab_order, request.user)
                AuditEvent.record(request, "lab.order.add", lab_order)
                if covering:
                    AuditEvent.record(request, "lab.order.covering", lab_order)
                if duplicates:
                    AuditEvent.record(request, "lab.order.duplicate_override", lab_order)
            return redirect(*back)
    return render(request, "lab/order.html", {"form": form, "patient": patient, "back": back, "duplicates": duplicates})


@require_perm("lab.collect")
def worklist(request):
    """Open tests oldest first, plus what was reported today, with the next step for the user's role."""
    items = LabOrderItem.objects.filter(order__hospital=request.hospital).filter(
        Q(status__in=LabOrderItem.OPEN) | Q(reported_at__date=timezone.localdate()),
    ).select_related("order__patient", "order__admission__bed__room__ward", "test")
    return render(request, "lab/worklist.html", {
        "items": items,
        "can_work": has_perm(request.membership, "lab.work"),
        "can_report": has_perm(request.membership, "lab.report"),
    })


def _locked_item(request, pk):
    """The item, row-locked for the rest of the transaction, so two clicks cannot both apply a step."""
    return get_object_or_404(LabOrderItem.objects.select_for_update(of=("self",)), pk=pk, order__hospital=request.hospital)


def _advance(request, pk, step, before):
    with transaction.atomic():
        item = _locked_item(request, pk)
        if item.status != before:
            return HttpResponseBadRequest(f"Only a test in status '{before}' can be marked {step}.")
        item.status = step
        setattr(item, f"{step}_by", request.user)
        setattr(item, f"{step}_at", timezone.now())
        item.save(update_fields=["status", f"{step}_by", f"{step}_at"])
        AuditEvent.record(request, f"lab.sample.{step}", item)
    return redirect("lab_worklist")


@require_perm("lab.collect")
@require_POST
def item_collect(request, pk):
    return _advance(request, pk, Status.COLLECTED, Status.ORDERED)


@require_perm("lab.work")
@require_POST
def item_receive(request, pk):
    return _advance(request, pk, Status.RECEIVED, Status.COLLECTED)


@require_perm("lab.work")
@require_http_methods(["GET", "POST"])
def item_result(request, pk):
    """Enter a received sample's result. The test's unit and range are copied onto the result."""
    item = get_object_or_404(LabOrderItem.objects.select_related("order__patient", "test"), pk=pk, order__hospital=request.hospital)
    if item.status != Status.RECEIVED:
        return HttpResponseBadRequest("Only a sample received in the lab can be reported.")
    form = ResultForm(request.POST or None, instance=item)
    if form.is_bound and form.is_valid():
        with transaction.atomic():
            if _locked_item(request, pk).status != Status.RECEIVED:
                return HttpResponseBadRequest("This test was reported or cancelled meanwhile.")
            item = form.save(commit=False)
            test = item.test
            item.unit, item.ref_low, item.ref_high, item.ref_text = test.unit, test.ref_low, test.ref_high, test.ref_text
            item.crit_low, item.crit_high = test.crit_low, test.crit_high
            item.status, item.reported_by, item.reported_at = Status.REPORTED, request.user, timezone.now()
            item.save(update_fields=["result_value", "result_text", "unit", "ref_low", "ref_high", "ref_text",
                                     "crit_low", "crit_high", "status", "reported_by", "reported_at"])
            AuditEvent.record(request, "lab.result.add", item)
        return redirect("lab_worklist")
    return render(request, "lab/result.html", {"form": form, "item": item})


@require_perm("lab.work")
@require_http_methods(["GET", "POST"])
def item_amend(request, pk):
    """Correct a reported result. The item shows the new result; a `LabResultAmendment` keeps the old
    one and the reason. The copied unit and range stay as they were reported."""
    item = get_object_or_404(LabOrderItem.objects.select_related("order__patient", "test"), pk=pk, order__hospital=request.hospital)
    if item.status != Status.REPORTED:
        return HttpResponseBadRequest("Only a reported result can be amended.")
    previous = (item.result_value, item.result_text)
    form = AmendForm(request.POST or None, instance=item, initial={"amendments": item.amendments.count()})
    if form.is_bound and form.is_valid():
        with transaction.atomic():
            if _locked_item(request, pk).amendments.count() != form.cleaned_data["amendments"]:
                return HttpResponseBadRequest("This result was amended meanwhile; reload and check it first.")
            LabResultAmendment.objects.create(item=item, previous_value=previous[0], previous_text=previous[1],
                                              reason=form.cleaned_data["reason"], amended_by=request.user)
            item = form.save(commit=False)
            item.critical_ack_by = item.critical_ack_at = None  # a new value needs a fresh look if it is critical
            item.save(update_fields=["result_value", "result_text", "critical_ack_by", "critical_ack_at"])
            AuditEvent.record(request, "lab.result.amend", item)
        return redirect("lab_report", item.order_id)
    return render(request, "lab/result.html", {"form": form, "item": item, "amend": True})


@require_perm("lab.cancel")
@require_POST
def item_cancel(request, pk):
    """Cancel a test not yet reported (doctor withdraws it, or the lab rejects the sample); a reason is required."""
    reason = request.POST.get("reason", "").strip()[:200]
    with transaction.atomic():
        item = _locked_item(request, pk)
        if item.status not in LabOrderItem.OPEN or not reason:
            return HttpResponseBadRequest("Only a test not yet reported can be cancelled, and a reason is required.")
        item.status, item.cancelled_by, item.cancelled_at, item.cancel_reason = Status.CANCELLED, request.user, timezone.now(), reason
        item.save(update_fields=["status", "cancelled_by", "cancelled_at", "cancel_reason"])
        cancel_charges(Charge.objects.filter(lab_item=item), request.user, f"Lab test cancelled: {reason}")
        AuditEvent.record(request, "lab.order_item.cancel", item)
    return redirect("lab_report", item.order_id)


@require_perm("lab.critical")
def critical(request):
    """Critical results not yet acknowledged, oldest first, for every doctor and nurse of the hospital."""
    items = LabOrderItem.objects.filter(UNACKNOWLEDGED_CRITICAL, order__hospital=request.hospital).select_related(
        "order__patient", "order__ordered_by", "order__admission__bed__room__ward", "test", "reported_by",
    ).order_by("reported_at")
    return render(request, "lab/critical.html", {"items": items})


@require_perm("lab.critical")
@require_POST
def item_acknowledge(request, pk):
    """A doctor or nurse records that they have seen a critical result (and acted on it)."""
    with transaction.atomic():
        item = _locked_item(request, pk)
        if not LabOrderItem.objects.filter(UNACKNOWLEDGED_CRITICAL, pk=item.pk).exists():
            return HttpResponseBadRequest("Only an unacknowledged critical result can be acknowledged.")
        item.critical_ack_by, item.critical_ack_at = request.user, timezone.now()
        item.save(update_fields=["critical_ack_by", "critical_ack_at"])
        AuditEvent.record(request, "lab.critical.acknowledge", item)
    if request.POST.get("next") == "report":
        return redirect("lab_report", item.order_id)
    return redirect("lab_critical")


@require_perm("lab.amended")
def amended(request):
    """Corrected results the signed-in doctor ordered, or that belong to a stay they attend, not yet read."""
    amendments = unseen_amendments_for(request.hospital, request.user).select_related(
        "item__test", "item__order__patient", "item__order__admission__bed__room__ward", "amended_by",
    ).order_by("amended_at")
    return render(request, "lab/amended.html", {"amendments": amendments})


@require_perm("lab.amended")
@require_POST
def amendment_seen(request, pk):
    """The ordering or attending doctor records that they have read a corrected result."""
    with transaction.atomic():
        amendment = get_object_or_404(unseen_amendments_for(request.hospital, request.user).select_for_update(of=("self",)), pk=pk)
        amendment.seen_by, amendment.seen_at = request.user, timezone.now()
        amendment.save(update_fields=["seen_by", "seen_at"])
        AuditEvent.record(request, "lab.amendment.seen", amendment.item)
    return redirect("lab_amended")


@require_perm("lab.report")
def report(request, pk):
    """Printable lab report of one order; tests not yet reported show their status."""
    lab_order = get_object_or_404(
        LabOrder.objects.select_related("patient", "visit__schedule__doctor__user", "visit__schedule__department",
                                        "admission__bed__room__ward", "admission__doctor__user", "ordered_by"),
        pk=pk, hospital=request.hospital,
    )
    AuditEvent.record(request, "lab.report.view", lab_order)
    return render(request, "lab/report.html", {
        "o": lab_order,
        "items": lab_order.items.select_related("test", "reported_by", "cancelled_by", "critical_ack_by").prefetch_related("amendments__amended_by", "amendments__seen_by"),
        "can_ack": has_perm(request.membership, "lab.critical"),
        "can_cancel": has_perm(request.membership, "lab.cancel"),
        "can_amend": has_perm(request.membership, "lab.work"),
    })
