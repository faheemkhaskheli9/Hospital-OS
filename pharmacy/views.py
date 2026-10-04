from datetime import timedelta

from django.db import transaction
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm

from .forms import AdjustForm, MedicineForm, ReceiveForm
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
