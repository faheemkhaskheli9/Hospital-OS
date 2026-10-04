from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django import forms
from django.db import transaction
from django.db.models import Max
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from hospitals.models import AuditEvent, Hospital
from hospitals.permissions import has_perm, require_perm
from ipd.models import Admission, Ward
from lab.models import LabTest
from opd.models import Department, Visit
from patients.models import Patient
from pharmacy.models import Medicine

from .models import Charge, Invoice, Payment, is_open_stay, statement

# tariff kind -> (catalogue model, price field, heading)
TARIFFS = {
    "department": (Department, "consultation_fee", "OPD consultation fee per department"),
    "ward": (Ward, "bed_day_rate", "Bed rate per night, by ward"),
    "lab_test": (LabTest, "price", "Lab test prices"),
    "medicine": (Medicine, "unit_price", "Medicine price per unit"),
}
price_field = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0)


@require_perm("billing.tariffs")
@require_http_methods(["GET", "POST"])
def tariffs(request):
    """Every chargeable item of the hospital with its current price. A price change only affects
    charges posted after it; existing charges keep the price they were posted at."""
    if request.method == "POST":
        kind = request.POST.get("kind")
        if kind not in TARIFFS:
            return HttpResponseBadRequest("Unknown tariff.")
        model, field, _ = TARIFFS[kind]
        obj = get_object_or_404(model, pk=request.POST.get("pk"), hospital=request.hospital)
        try:
            price = price_field.clean(request.POST.get("price"))
        except forms.ValidationError as e:
            return HttpResponseBadRequest(f"Invalid price: {' '.join(e.messages)}")
        setattr(obj, field, price)
        obj.save(update_fields=[field])
        AuditEvent.record(request, "billing.tariff.update", obj)
        return redirect(f"{request.path}#{kind}")
    sections = [
        {"kind": kind, "title": title, "rows": [(o, getattr(o, field)) for o in model.objects.filter(hospital=request.hospital)]}
        for kind, (model, field, title) in TARIFFS.items()
    ]
    return render(request, "billing/tariffs.html", {"sections": sections})


class PaymentForm(forms.ModelForm):
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))

    class Meta:
        model = Payment
        fields = ["kind", "method", "amount", "note"]

    def __init__(self, *args, owner, **kwargs):
        super().__init__(*args, **kwargs)
        self.owner = owner

    def clean(self):
        data = super().clean()
        open_stay = is_open_stay(self.owner)
        if data.get("kind") == Payment.Kind.DEPOSIT and not open_stay:
            self.add_error("kind", "A deposit is taken on an open admission only.")
        if data.get("kind") == Payment.Kind.REFUND and data.get("amount"):
            credit = statement(self.owner)["credit"]
            if open_stay:
                self.add_error("kind", "Refund after discharge, once the stay's bill is final.")
            elif data["amount"] > credit:
                self.add_error("amount", f"Only {max(credit, 0)} is owed to the patient.")
        return data


OWNERS = {"visit": Visit, "admission": Admission}


def _locked_owner(request, kind, pk):
    if kind not in OWNERS:
        raise Http404
    return get_object_or_404(OWNERS[kind].objects.select_for_update(of=("self",)), pk=pk, hospital=request.hospital)


def _render_account(request, kind, owner, form=None, status=200):
    st = statement(owner)
    return render(request, "billing/account.html", {
        **st, "kind": kind, "owner": owner, "patient": owner.patient, "open_stay": is_open_stay(owner),
        "invoices": owner.invoices.all(), "form": form or PaymentForm(owner=owner),
        "can_collect": has_perm(request.membership, "billing.collect"),
        "uninvoiced": any(c.invoice_id is None and c.cancelled_at is None for c in st["charges"]),
    }, status=status)


@require_perm("billing.view")
def account(request, kind, pk):
    """One visit's or admission's bill: charges, payments, balance. For an open stay this is the
    running bill (bed nights to date added at today's rates)."""
    if kind not in OWNERS:
        raise Http404
    owner = get_object_or_404(OWNERS[kind].objects.select_related("patient"), pk=pk, hospital=request.hospital)
    AuditEvent.record(request, "billing.account.view", owner)
    return _render_account(request, kind, owner)


@require_perm("billing.collect")
@require_POST
def payment_add(request, kind, pk):
    with transaction.atomic():  # the account row lock serialises payments, so a refund never exceeds the credit
        owner = _locked_owner(request, kind, pk)
        form = PaymentForm(request.POST, owner=owner)
        if not form.is_valid():
            return _render_account(request, kind, owner, form, status=400)
        payment = form.save(commit=False)
        payment.hospital, payment.patient_id, payment.received_by = request.hospital, owner.patient_id, request.user
        setattr(payment, kind, owner)
        payment.save()
        AuditEvent.record(request, f"billing.{payment.kind}.add", payment)
    return redirect("billing_account", kind, pk)


@require_perm("billing.collect")
@require_POST
def invoice_issue(request, kind, pk):
    with transaction.atomic():
        owner = _locked_owner(request, kind, pk)
        if is_open_stay(owner):
            return HttpResponseBadRequest("Invoice after discharge; until then the account page is the running bill.")
        charges = list(owner.charges.filter(invoice__isnull=True, cancelled_at__isnull=True))
        if not charges:
            return HttpResponseBadRequest("Nothing to invoice.")
        Hospital.objects.select_for_update().get(pk=request.hospital.pk)  # serialises invoice numbers
        number = (Invoice.objects.filter(hospital=request.hospital).aggregate(n=Max("number"))["n"] or 0) + 1
        invoice = Invoice.objects.create(hospital=request.hospital, number=number, patient_id=owner.patient_id, total=sum(c.amount for c in charges),
                                         issued_by=request.user, **{kind: owner})
        # ponytail: queryset update skips Charge.save's guard; it only ever writes `invoice`, once
        Charge.objects.filter(pk__in=[c.pk for c in charges]).update(invoice=invoice)
        AuditEvent.record(request, "billing.invoice.issue", invoice)
    return redirect("billing_invoice", invoice.pk)


@require_perm("billing.view")
def invoice_detail(request, pk):
    """Printable invoice, with the account's payments and balance as of now."""
    invoice = get_object_or_404(Invoice.objects.select_related("patient", "visit__schedule__department", "admission", "issued_by"),
                                pk=pk, hospital=request.hospital)
    owner = invoice.visit or invoice.admission
    st = statement(owner)
    AuditEvent.record(request, "billing.invoice.view", invoice)
    return render(request, "billing/invoice.html", {
        "invoice": invoice, "patient": invoice.patient, "owner": owner, "lines": invoice.charges.select_related("cancelled_by"),
        "payments": st["payments"], "paid": st["paid"], "balance": st["balance"], "credit": st["credit"],
    })


@require_perm("billing.report")
def cash_report(request):
    """Every payment, deposit and refund taken on one day (local time), with totals per method and per staff member."""
    try:
        day = date.fromisoformat(request.GET["date"]) if request.GET.get("date") else timezone.localdate()
    except ValueError:
        return HttpResponseBadRequest("Invalid date.")
    start = timezone.make_aware(datetime.combine(day, time.min))
    payments = list(Payment.objects.filter(hospital=request.hospital, received_at__gte=start, received_at__lt=start + timedelta(days=1))
                    .select_related("patient", "received_by"))
    by_method, by_staff = {}, {}
    for p in payments:
        by_method[p.get_method_display()] = by_method.get(p.get_method_display(), 0) + p.signed
        by_staff[str(p.received_by or "—")] = by_staff.get(str(p.received_by or "—"), 0) + p.signed
    AuditEvent.record(request, "billing.cash_report.view", request.hospital)
    return render(request, "billing/cash_report.html", {
        "day": day, "payments": payments, "by_method": sorted(by_method.items()), "by_staff": sorted(by_staff.items()),
        "net": sum((p.signed for p in payments), Decimal(0)),
    })


@require_perm("billing.view")
def patient_charges(request, patient_pk):
    """A patient's charges from every module, oldest first, with the total still payable before invoicing."""
    patient = get_object_or_404(Patient, pk=patient_pk, hospital=request.hospital)
    charges = list(patient.charges.select_related("visit", "admission", "created_by", "cancelled_by"))
    AuditEvent.record(request, "billing.charges.view", patient)
    return render(request, "billing/charges.html", {
        "patient": patient, "charges": charges, "open_stays": patient.admissions.filter(discharged_at__isnull=True),
        "total": sum((c.amount for c in charges if c.cancelled_at is None), 0),
    })
