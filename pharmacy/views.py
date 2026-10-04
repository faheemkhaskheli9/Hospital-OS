from datetime import timedelta

from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from billing.models import charge_dispensing
from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm
from opd.models import Prescription

from .forms import AdjustForm, DispenseForm, MedicineForm, ReceiveForm
from .models import NEAR_EXPIRY_DAYS, Batch, Medicine, StockMovement

Kind = StockMovement.Kind


def _stock(**batch_filter):
    return Coalesce(Sum("batches__movements__quantity", filter=Q(**{f"batches__{k}": v for k, v in batch_filter.items()})), 0)


@require_perm("pharmacy.catalogue")
@require_http_methods(["GET", "POST"])
def medicines(request):
    """The formulary with stock per medicine: usable, expiring soon, and expired but not yet written off."""
    form = MedicineForm(request.POST or None, hospital=request.hospital)
    if form.is_bound and form.is_valid():
        medicine = form.save(commit=False)
        medicine.hospital = request.hospital
        medicine.save()
        AuditEvent.record(request, "pharmacy.medicine.add", medicine)
        return redirect("pharmacy_medicines")
    today = timezone.localdate()
    rows = Medicine.objects.filter(hospital=request.hospital).annotate(
        usable=_stock(expiry__gte=today),
        expiring=_stock(expiry__gte=today, expiry__lte=today + timedelta(days=NEAR_EXPIRY_DAYS)),
        expired=_stock(expiry__lt=today),
    )
    return render(request, "pharmacy/medicines.html", {"form": form, "medicines": rows, "near_days": NEAR_EXPIRY_DAYS})


def _render_medicine(request, medicine, form=None, receive_form=None, adjust_form=None, adjust_batch=None, status=200):
    can_stock = has_perm(request.membership, "pharmacy.stock")
    return render(request, "pharmacy/medicine.html", {
        "m": medicine,
        "form": form or MedicineForm(instance=medicine, hospital=request.hospital),
        "batches": Batch.with_balance().filter(medicine=medicine),
        "movements": StockMovement.objects.filter(batch__medicine=medicine).select_related("batch", "created_by")[:100],
        "can_stock": can_stock,
        "receive_form": receive_form or ReceiveForm(medicine=medicine),
        "adjust_form": adjust_form or AdjustForm(),
        "adjust_batch": adjust_batch,
    }, status=status)


@require_perm("pharmacy.catalogue")
@require_http_methods(["GET", "POST"])
def medicine_detail(request, pk):
    """Edit a medicine's details; batches with their balance and the stock ledger."""
    medicine = get_object_or_404(Medicine, pk=pk, hospital=request.hospital)
    form = MedicineForm(request.POST or None, instance=medicine, hospital=request.hospital)
    if form.is_bound and form.is_valid():
        form.save()
        AuditEvent.record(request, "pharmacy.medicine.update", medicine)
        return redirect("pharmacy_medicine", medicine.pk)
    return _render_medicine(request, medicine, form=form)


@require_perm("pharmacy.catalogue")
@require_POST
def medicine_toggle(request, pk):
    """Deactivate or reactivate; batches and their stock stay."""
    medicine = get_object_or_404(Medicine, pk=pk, hospital=request.hospital)
    medicine.is_active = not medicine.is_active
    medicine.save(update_fields=["is_active"])
    AuditEvent.record(request, "pharmacy.medicine.update", medicine)
    return redirect("pharmacy_medicines")


@require_perm("pharmacy.stock")
@require_POST
def receive(request, pk):
    """Receive stock into a new batch, or top up an existing batch with the same number and expiry."""
    medicine = get_object_or_404(Medicine, pk=pk, hospital=request.hospital)
    form = ReceiveForm(request.POST, medicine=medicine)
    if not form.is_valid():
        return _render_medicine(request, medicine, receive_form=form, status=400)
    data = form.cleaned_data
    with transaction.atomic():
        batch, _ = Batch.objects.get_or_create(
            medicine=medicine, batch_no=data["batch_no"],
            defaults={"hospital": request.hospital, "expiry": data["expiry"], "created_by": request.user},
        )
        movement = StockMovement.objects.create(hospital=request.hospital, batch=batch, kind=Kind.RECEIVED,
                                                quantity=data["quantity"], reason=data["reason"], created_by=request.user)
        AuditEvent.record(request, "pharmacy.stock.receive", movement)
    return redirect("pharmacy_medicine", medicine.pk)


@require_perm("pharmacy.stock")
@require_POST
def adjust(request, pk):
    """Correct a batch's stock (count difference, damage, expired write-off). The balance never goes below zero."""
    batch = get_object_or_404(Batch.objects.select_related("medicine"), pk=pk, hospital=request.hospital)
    form = AdjustForm(request.POST)
    if form.is_valid():
        with transaction.atomic():
            Batch.objects.select_for_update().get(pk=batch.pk)  # serialise movements on this batch
            if batch.balance() + form.cleaned_data["quantity"] < 0:
                form.add_error("quantity", f"Only {batch.balance()} in stock in this batch.")
            else:
                movement = StockMovement.objects.create(hospital=request.hospital, batch=batch, kind=Kind.ADJUSTED,
                                                        created_by=request.user, **form.cleaned_data)
                AuditEvent.record(request, "pharmacy.stock.adjust", movement)
                return redirect("pharmacy_medicine", batch.medicine_id)
    return _render_medicine(request, batch.medicine, adjust_form=form, adjust_batch=batch, status=400)


@require_perm("pharmacy.dispense")
@require_GET
def dispense_queue(request):
    """Active prescriptions to fill: the last 7 days', or one looked up by Rx number."""
    rx = request.GET.get("rx", "").strip().lstrip("#")
    rows = Prescription.objects.filter(hospital=request.hospital, cancelled_at__isnull=True)
    if rx:
        rows = rows.filter(pk=int(rx) if rx.isdigit() else 0)
    else:
        rows = rows.filter(written_at__gte=timezone.now() - timedelta(days=7))
    rows = rows.select_related("visit__patient", "written_by").annotate(
        lines=Count("items", distinct=True),
        filled=Count("items", filter=Q(items__dispensings__isnull=False), distinct=True),
    ).order_by("-written_at")
    return render(request, "pharmacy/dispense_queue.html", {"rows": rows, "rx": rx})


def _render_dispense(request, rx, form=None, form_item=None, status=200):
    return render(request, "pharmacy/dispense.html", {
        "p": rx,
        "items": rx.items.annotate(dispensed=Coalesce(Sum("dispensings__quantity"), 0) * -1),
        "movements": StockMovement.objects.filter(prescription_item__prescription=rx).select_related("batch__medicine", "created_by")
                                          .annotate(units=F("quantity") * -1),
        "form": form, "form_item": form_item,
        "medicines": Medicine.objects.filter(hospital=request.hospital, is_active=True),
    }, status=status)


@require_perm("pharmacy.dispense")
@require_http_methods(["GET", "POST"])
def dispense(request, pk):
    """Hand over stock for one prescription line, taken from the earliest-expiring usable batches."""
    rx = get_object_or_404(Prescription.objects.select_related("visit__patient", "visit__schedule__doctor__user", "written_by"),
                           pk=pk, hospital=request.hospital)
    if request.method == "GET":
        AuditEvent.record(request, "pharmacy.prescription.view", rx)
        return _render_dispense(request, rx)
    form = DispenseForm(request.POST, prescription=rx)
    if not form.is_valid():
        return _render_dispense(request, rx, form, str(form.data.get("item")), status=400)
    item, medicine, quantity = (form.cleaned_data[k] for k in ("item", "medicine", "quantity"))
    with transaction.atomic():
        # lock the prescription (vs. cancellation) and the medicine's usable batches (vs. other movements)
        if Prescription.objects.select_for_update().get(pk=rx.pk).cancelled_at:
            return HttpResponseBadRequest("This prescription was cancelled; do not dispense.")
        batches = list(Batch.objects.select_for_update().filter(medicine=medicine, expiry__gte=timezone.localdate()).order_by("expiry", "pk"))
        on_hand = dict(Batch.with_balance().filter(pk__in=[b.pk for b in batches]).values_list("pk", "on_hand"))
        if sum(on_hand.values()) < quantity:
            form.add_error("quantity", f"Only {sum(on_hand.values())} usable in stock.")
        else:
            remaining = quantity
            for batch in batches:
                take = min(on_hand[batch.pk], remaining)
                if take > 0:
                    movement = StockMovement.objects.create(hospital=request.hospital, batch=batch, kind=Kind.DISPENSED, quantity=-take,
                                                            prescription_item=item, reason=f"Rx #{rx.pk}", created_by=request.user)
                    charge_dispensing(movement, medicine, request.user)
                    AuditEvent.record(request, "pharmacy.stock.dispense", movement)
                    remaining -= take
            return redirect("pharmacy_dispense", rx.pk)
    return _render_dispense(request, rx, form, str(item.pk), status=400)
