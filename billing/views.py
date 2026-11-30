import csv
from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django import forms
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from hospitals.models import AuditEvent
from hospitals.permissions import has_perm, require_perm
from ipd.models import Admission, Bed, Ward
from lab.models import LabTest
from opd.models import Department, Visit
from patients.models import Patient
from pharmacy.models import Medicine

from .models import (
    Charge, CreditNote, Invoice, Payment, Service, TillClose, cancel_charges, is_open_stay, next_number, statement, till_expected,
)

# tariff kind -> (catalogue model, price field, heading)
TARIFFS = {
    "department": (Department, "consultation_fee", "OPD consultation fee per department"),
    "ward": (Ward, "bed_day_rate", "Bed rate per night, by ward"),
    "lab_test": (LabTest, "price", "Lab test prices"),
    "medicine": (Medicine, "unit_price", "Medicine price per unit"),
    "service": (Service, "price", "Services (registration, procedures, dressings)"),
}
price_field = forms.DecimalField(max_digits=12, decimal_places=2, min_value=0)


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = ["name", "price"]

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.hospital = hospital

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Service.objects.filter(hospital=self.hospital, name__iexact=name).exists():
            raise forms.ValidationError("This service is already listed; change its price instead.")
        return name


@require_perm("billing.tariffs")
@require_http_methods(["GET", "POST"])
def tariffs(request):
    """Every chargeable item of the hospital with its current price. A price change only affects
    charges posted after it; existing charges keep the price they were posted at."""
    service_form = ServiceForm(hospital=request.hospital)
    if request.method == "POST" and request.POST.get("action") == "add_service":
        service_form = ServiceForm(request.POST, hospital=request.hospital)
        if service_form.is_valid():
            service = service_form.save(commit=False)
            service.hospital = request.hospital
            service.save()
            AuditEvent.record(request, "billing.service.add", service)
            return redirect(f"{request.path}#service")
    elif request.method == "POST" and request.POST.get("action") == "toggle_service":
        # a retired service leaves the bill's picker; charges already posted keep its name and price
        service = get_object_or_404(Service, pk=request.POST.get("pk"), hospital=request.hospital)
        service.is_active = not service.is_active
        service.save(update_fields=["is_active"])
        AuditEvent.record(request, "billing.service.update", service)
        return redirect(f"{request.path}#service")
    elif request.method == "POST":
        kind = request.POST.get("kind")
        if kind not in TARIFFS:
            return HttpResponseBadRequest("Unknown tariff.")
        model, field, _ = TARIFFS[kind]
        obj = get_object_or_404(model, pk=request.POST.get("pk"), hospital=request.hospital)
        try:
            price = price_field.clean(request.POST.get("price"))
        except forms.ValidationError as e:
            return HttpResponseBadRequest(f"Invalid price: {' '.join(e.messages)}")
        old = getattr(obj, field)
        setattr(obj, field, price)
        obj.save(update_fields=[field])
        AuditEvent.record(request, "billing.tariff.update", obj, f"{field}: {old} → {price}")
        return redirect(f"{request.path}#{kind}")
    sections = [
        {"kind": kind, "title": title, "rows": [(o, getattr(o, field)) for o in model.objects.filter(hospital=request.hospital)]}
        for kind, (model, field, title) in TARIFFS.items()
    ]
    return render(request, "billing/tariffs.html", {"sections": sections, "service_form": service_form},
                  status=400 if service_form.errors else 200)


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


class ServiceChargeForm(forms.Form):
    """A listed service brings its own name and price (the hand-typed ones are ignored), so the same
    service is always billed at the same price. Anything not listed is described and priced by hand,
    by staff who may adjust bills (`can_price`); everyone else bills from the list only."""
    service = forms.ModelChoiceField(queryset=Service.objects.none(), required=False, empty_label="Other (describe and price below)")
    description = forms.CharField(max_length=200, required=False, help_text="e.g. Registration fee, Dressing, ECG")
    quantity = forms.IntegerField(min_value=1, max_value=1000, initial=1)
    unit_price = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False)

    def __init__(self, *args, hospital, can_price, **kwargs):
        super().__init__(*args, **kwargs)
        # price 0 means "not charged", as for every tariff
        self.fields["service"].queryset = Service.objects.filter(hospital=hospital, is_active=True, price__gt=0)
        if not can_price:  # pricing by hand is an adjustment: without billing.adjust, listed services only
            self.fields["service"].required, self.fields["service"].empty_label = True, None
            del self.fields["description"], self.fields["unit_price"]

    def clean(self):
        data = super().clean()
        if service := data.get("service"):
            data["description"], data["unit_price"] = service.name, service.price
            self.errors.pop("unit_price", None)
        elif "unit_price" in self.fields:
            for field in ("description", "unit_price"):
                if data.get(field) in (None, "") and field not in self.errors:
                    self.add_error(field, "Required unless a listed service is picked.")
        return data


class DiscountForm(forms.Form):
    prefix = "discount"  # the payment form on the same page has an `amount` too
    amount = forms.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"), required=False)
    percent = forms.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0.01"), max_value=100, required=False,
                                 label="or percent", help_text="Of the account's charges before discounts.")
    reason = forms.CharField(max_length=190)  # room for the " (10%)" the percent adds

    def clean(self):
        data = super().clean()
        if (data.get("amount") is None) == (data.get("percent") is None) and not self.errors:
            raise forms.ValidationError("Enter either an amount or a percent.")
        return data


def _render_account(request, kind, owner, status=200, **forms_):
    st = statement(owner)
    return render(request, "billing/account.html", {
        **st, "kind": kind, "owner": owner, "patient": owner.patient, "open_stay": is_open_stay(owner),
        "invoices": owner.invoices.select_related("credit_note"), "form": forms_.get("form") or PaymentForm(owner=owner),
        "service_form": forms_.get("service_form") or ServiceChargeForm(
            hospital=request.hospital, can_price=has_perm(request.membership, "billing.adjust")), "discount_form": forms_.get("discount_form") or DiscountForm(),
        "can_collect": has_perm(request.membership, "billing.collect"),
        "can_adjust": has_perm(request.membership, "billing.adjust"),
        "closed_visit": kind == "visit" and owner.status == Visit.Status.CANCELLED,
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
            return _render_account(request, kind, owner, status=400, form=form)
        payment = form.save(commit=False)
        payment.hospital, payment.patient_id, payment.received_by = request.hospital, owner.patient_id, request.user
        setattr(payment, kind, owner)
        payment.number = next_number(Payment, request.hospital)
        payment.save()
        AuditEvent.record(request, f"billing.{payment.kind}.add", payment)
    return redirect("billing_account", kind, pk)


def _charge(request, kind, owner, source, description, quantity, unit_price):
    return Charge.objects.create(hospital=request.hospital, patient_id=owner.patient_id, source=source, description=description,
                                 quantity=quantity, unit_price=unit_price, created_by=request.user, **{kind: owner})


@require_perm("billing.collect")
@require_POST
def service_add(request, kind, pk):
    """A service no module charges for (registration fee, dressing, procedure): from the hospital's
    service list at its fixed price, or priced by hand."""
    with transaction.atomic():
        owner = _locked_owner(request, kind, pk)
        if kind == "visit" and owner.status == Visit.Status.CANCELLED:
            return HttpResponseBadRequest("This visit was cancelled.")
        form = ServiceChargeForm(request.POST, hospital=request.hospital,
                                 can_price=has_perm(request.membership, "billing.adjust"))
        if not form.is_valid():
            return _render_account(request, kind, owner, status=400, service_form=form)
        d = form.cleaned_data
        charge = _charge(request, kind, owner, Charge.Source.SERVICE, d["description"], d["quantity"], d["unit_price"])
        AuditEvent.record(request, "billing.charge.add", charge)
    return redirect("billing_account", kind, pk)


@require_perm("billing.adjust")
@require_POST
def discount_add(request, kind, pk):
    """A discount on the account, as an amount or a percent of the charges before discounts, never more
    than what is charged, so the bill cannot go below zero. Discounts above the hospital's cap (all of
    the account's discounts together) need the admin."""
    with transaction.atomic():  # the account lock keeps two discounts from both passing the check
        owner = _locked_owner(request, kind, pk)
        form = DiscountForm(request.POST)
        if form.is_valid():
            st = statement(owner)
            given = -sum((c.amount for c in st["charges"] if c.source == Charge.Source.DISCOUNT and c.cancelled_at is None), Decimal(0))
            gross, percent, reason = st["charged"] + given, form.cleaned_data["percent"], form.cleaned_data["reason"]
            amount = form.cleaned_data["amount"] or (gross * percent / 100).quantize(Decimal("0.01"))
            cap = request.hospital.discount_cap_percent
            if percent:
                reason = f"{reason} ({percent.normalize():f}%)"
            if amount > st["charged"] or amount <= 0:
                form.add_error(None, f"The discount cannot exceed the {max(st['charged'], 0)} charged.")
            elif (given + amount) * 100 > gross * cap and not has_perm(request.membership, "billing.discount_over_cap"):
                form.add_error(None, f"Discounts above {cap}% of this account's {gross} need the hospital admin.")
        if not form.is_valid():
            return _render_account(request, kind, owner, status=400, discount_form=form)
        charge = _charge(request, kind, owner, Charge.Source.DISCOUNT, reason, 1, amount)
        AuditEvent.record(request, "billing.discount.add", charge)
    return redirect("billing_account", kind, pk)


@require_perm("billing.adjust")
@require_POST
def charge_cancel(request, pk):
    """Write off one charge (or withdraw a discount) with a reason. It stays on record, struck through;
    if it was invoiced already, the account shows the credit."""
    reason = request.POST.get("reason", "").strip()
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    charge = get_object_or_404(Charge, pk=pk, hospital=request.hospital)
    kind = "visit" if charge.visit_id else "admission"
    with transaction.atomic():
        owner = _locked_owner(request, kind, charge.visit_id or charge.admission_id)
        charge.refresh_from_db()
        if charge.cancelled_at:
            return HttpResponseBadRequest("This charge is already cancelled.")
        if statement(owner)["charged"] - charge.amount < 0:
            return HttpResponseBadRequest("The discounts would exceed the charges; withdraw a discount first.")
        cancel_charges(Charge.objects.filter(pk=charge.pk), request.user, reason)
        AuditEvent.record(request, "billing.charge.cancel", charge)
    return redirect("billing_account", kind, owner.pk)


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
        invoice = Invoice.objects.create(hospital=request.hospital, number=next_number(Invoice, request.hospital), patient_id=owner.patient_id, total=sum(c.amount for c in charges),
                                         issued_by=request.user, **{kind: owner})
        # ponytail: queryset update skips Charge.save's guard; it only ever writes `invoice` (set here, cleared by invoice_void)
        Charge.objects.filter(pk__in=[c.pk for c in charges]).update(invoice=invoice)
        AuditEvent.record(request, "billing.invoice.issue", invoice)
    return redirect("billing_invoice", invoice.pk)


@require_perm("billing.adjust")
@require_POST
def invoice_void(request, pk):
    """Void an invoice with a numbered credit note. Its charges become uninvoiced again, so the next
    "Issue invoice" bills what is live now (write-offs and later discounts included) on one invoice."""
    reason = request.POST.get("reason", "").strip()[:200]
    if not reason:
        return HttpResponseBadRequest("A reason is required.")
    invoice = get_object_or_404(Invoice, pk=pk, hospital=request.hospital)
    with transaction.atomic():  # the account lock orders this against issuing and charging on the same account
        _locked_owner(request, "visit" if invoice.visit_id else "admission", invoice.visit_id or invoice.admission_id)
        if CreditNote.objects.filter(invoice=invoice).exists():
            return HttpResponseBadRequest("This invoice is already void.")
        charges = list(invoice.charges.all())
        note = CreditNote.objects.create(
            hospital=request.hospital, number=next_number(CreditNote, request.hospital), invoice=invoice, reason=reason,
            issued_by=request.user, lines=[{"item": f"{c.get_source_display()} · {c.description}", "quantity": c.quantity,
                                            "unit_price": str(c.unit_price), "amount": str(c.amount),
                                            "cancelled": bool(c.cancelled_at)} for c in charges])
        Charge.objects.filter(pk__in=[c.pk for c in charges]).update(invoice=None)
        AuditEvent.record(request, "billing.credit_note.issue", note)
    return redirect("billing_invoice", invoice.pk)


@require_perm("billing.view")
def invoice_detail(request, pk):
    """Printable invoice, with the account's payments and balance as of now. A voided one shows its
    credit note and the lines as they were when voided."""
    invoice = get_object_or_404(Invoice.objects.select_related("patient", "visit__schedule__department", "admission", "issued_by",
                                                               "credit_note__issued_by"), pk=pk, hospital=request.hospital)
    owner = invoice.visit or invoice.admission
    st = statement(owner)
    note = getattr(invoice, "credit_note", None)
    AuditEvent.record(request, "billing.invoice.view", invoice)
    return render(request, "billing/invoice.html", {
        "invoice": invoice, "patient": invoice.patient, "owner": owner, "credit_note": note,
        "lines": None if note else invoice.charges.select_related("cancelled_by"),
        "can_void": not note and has_perm(request.membership, "billing.adjust"),
        "payments": st["payments"], "paid": st["paid"], "balance": st["balance"], "credit": st["credit"],
    })


@require_perm("billing.view")
def payment_receipt(request, pk):
    """Printable receipt for one payment, deposit or refund, with the account's balance as of now."""
    payment = get_object_or_404(Payment.objects.select_related("patient", "visit__schedule__department", "admission", "received_by"),
                                pk=pk, hospital=request.hospital)
    owner = payment.visit or payment.admission
    st = statement(owner)
    AuditEvent.record(request, "billing.receipt.view", payment)
    return render(request, "billing/receipt.html", {
        "payment": payment, "patient": payment.patient, "owner": owner, "kind": "visit" if payment.visit_id else "admission",
        "balance": st["balance"], "credit": st["credit"],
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
        "till_closes": TillClose.objects.filter(hospital=request.hospital, closed_at__gte=start, closed_at__lt=start + timedelta(days=1))
                                        .select_related("cashier", "signed_off_by"),
        # on any day, so an old one is not forgotten
        "awaiting_signoff": TillClose.objects.filter(hospital=request.hospital, needs_signoff=True, signed_off_at__isnull=True)
                                             .select_related("cashier").order_by("closed_at"),
        "can_signoff": has_perm(request.membership, "billing.till_signoff"),
    })


class TillCloseForm(forms.Form):
    opening_float = forms.DecimalField(label="Opening float (change money you started with)", max_digits=12, decimal_places=2, min_value=0)
    counted = forms.DecimalField(label="Cash counted in the drawer", max_digits=12, decimal_places=2, min_value=0)
    reason = forms.CharField(max_length=200, required=False, label="Reason for any difference")


@require_perm("billing.collect")
@require_http_methods(["GET", "POST"])
def till_close(request):
    """The signed-in cashier closes their shift: cash counted vs. the opening float plus their cash taken
    since their last close. A difference above the hospital's threshold waits for a supervisor's sign-off."""
    hospital = request.hospital
    last = TillClose.objects.filter(hospital=hospital, cashier=request.user).first()
    since = last.closed_at if last else None
    form = TillCloseForm(request.POST or None, initial={"opening_float": hospital.till_float})
    if form.is_valid():
        with transaction.atomic():
            # ponytail: the hospital row serialises closes (as receipt numbers do); a payment whose insert commits
            # after this read but with an earlier received_at falls between two closes — per-cashier locks if it bites
            next_number(Payment, hospital)
            last = TillClose.objects.filter(hospital=hospital, cashier=request.user).first()
            since, now = (last.closed_at if last else None), timezone.now()
            opening_float = form.cleaned_data["opening_float"]
            expected = opening_float + till_expected(hospital, request.user, since, now)
            counted, reason = form.cleaned_data["counted"], form.cleaned_data["reason"].strip()
            if counted != expected and not reason:
                form.add_error("reason", f"The count differs from the expected {expected}; say why.")
            else:
                close = TillClose.objects.create(
                    hospital=hospital, cashier=request.user, opened_at=since, closed_at=now, opening_float=opening_float,
                    expected=expected, counted=counted, reason=reason,
                    needs_signoff=abs(counted - expected) > hospital.till_signoff_above)
                AuditEvent.record(request, "billing.till.close", close,
                                  f"float {opening_float}; expected {expected}; counted {counted}")
                return redirect("billing_till")
    return render(request, "billing/till.html", {
        "form": form, "since": since, "taken": till_expected(hospital, request.user, since, timezone.now()),
        "closes": TillClose.objects.filter(hospital=hospital, cashier=request.user)[:10],
    }, status=400 if form.errors else 200)


@require_perm("billing.till_signoff")
@require_POST
def till_signoff(request, pk):
    """A billing officer or admin other than the cashier confirms a till close's difference."""
    with transaction.atomic():
        close = get_object_or_404(TillClose.objects.select_for_update(), pk=pk, hospital=request.hospital)
        if not close.awaiting_signoff:
            return HttpResponseBadRequest("This till close does not need a sign-off.")
        if close.cashier_id == request.user.pk:
            return HttpResponseBadRequest("Someone other than the cashier must sign off their till.")
        close.signed_off_by, close.signed_off_at = request.user, timezone.now()
        close.save(update_fields=["signed_off_by", "signed_off_at"])
        AuditEvent.record(request, "billing.till.signoff", close, f"difference {close.difference}")
    return redirect(f"{reverse('billing_cash_report')}?date={timezone.localdate(close.closed_at).isoformat()}")


REPORT_MAX_DAYS = 92


@require_perm("billing.report")
def reports(request):
    """Census and revenue per day over a date range (local time, default the last 7 days).
    Census = patients in a bed at the midnight that ends the day (the same census bed nights are
    billed by); for today it is the patients in a bed now. Revenue = charges posted that day and not
    cancelled since, by source; collections = payments net of refunds."""
    today = timezone.localdate()
    try:
        last = date.fromisoformat(request.GET["to"]) if request.GET.get("to") else today
        first = date.fromisoformat(request.GET["from"]) if request.GET.get("from") else last - timedelta(days=6)
    except ValueError:
        return HttpResponseBadRequest("Invalid date.")
    if not first <= last or (last - first).days >= REPORT_MAX_DAYS:
        return HttpResponseBadRequest(f"'From' must be on or before 'to', at most {REPORT_MAX_DAYS} days apart.")
    midnight = lambda d: timezone.make_aware(datetime.combine(d, time.min))
    start, end = midnight(first), midnight(last + timedelta(days=1))
    hospital = request.hospital

    days = {}
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        days[d] = {"day": d, "admitted": 0, "discharged": 0, "died": 0, "census": 0, "visits": 0,
                   "revenue": {s: Decimal(0) for s in Charge.Source.values}, "collected": Decimal(0)}
    day_list = list(days)
    day_ends = [midnight(d + timedelta(days=1)) for d in day_list]
    stays = Admission.objects.filter(hospital=hospital, admitted_at__lt=end).exclude(discharged_at__lt=start).values_list(
        "admitted_at", "discharged_at", "outcome")
    lengths = []
    for admitted_at, discharged_at, outcome in stays:
        if (row := days.get(timezone.localdate(admitted_at))):
            row["admitted"] += 1
        if discharged_at and (row := days.get(timezone.localdate(discharged_at))):
            row["discharged"] += 1
            row["died"] += outcome == Admission.Outcome.DIED
            lengths.append(max(1, (timezone.localdate(discharged_at) - timezone.localdate(admitted_at)).days))
        # in the census of every day whose closing midnight is after admission and not after discharge
        for i in range(bisect_right(day_ends, admitted_at), bisect_right(day_ends, discharged_at) if discharged_at else len(day_ends)):
            days[day_list[i]]["census"] += 1
    by_department = {}
    for day, department in (Visit.objects.filter(hospital=hospital, date__range=(first, last)).exclude(status=Visit.Status.CANCELLED)
                            .values_list("date", "schedule__department__name")):
        days[day]["visits"] += 1
        by_department[department] = by_department.get(department, 0) + 1
    # plain tuples, not model instances: a 92-day range can hold hundreds of thousands of charges
    for created_at, source, quantity, unit_price in Charge.objects.filter(
            hospital=hospital, created_at__gte=start, created_at__lt=end, cancelled_at__isnull=True,
    ).values_list("created_at", "source", "quantity", "unit_price").iterator(chunk_size=5000):
        amount = quantity * unit_price
        days[timezone.localdate(created_at)]["revenue"][source] += -amount if source == Charge.Source.DISCOUNT else amount
    for received_at, kind, amount in Payment.objects.filter(hospital=hospital, received_at__gte=start, received_at__lt=end).values_list(
            "received_at", "kind", "amount").iterator(chunk_size=5000):
        days[timezone.localdate(received_at)]["collected"] += -amount if kind == Payment.Kind.REFUND else amount

    rows = list(days.values())
    for row in rows:
        row["revenue_cells"] = list(row["revenue"].values())
        row["revenue_total"] = sum(row["revenue_cells"])
    # ponytail: occupancy uses today's in-service bed count for every day; keep bed history if beds change often
    beds = Bed.objects.filter(hospital=hospital).exclude(status=Bed.Status.OUT_OF_SERVICE).count()
    patient_days = sum(r["census"] for r in rows)
    totals = {k: sum(r[k] for r in rows) for k in ("admitted", "discharged", "died", "visits", "revenue_total", "collected")}
    revenue_by_source = [sum(cells) for cells in zip(*(r["revenue_cells"] for r in rows))]
    if request.GET.get("format") == "csv":
        # Numbers and dates only (no staff-typed text), so no spreadsheet formula injection to guard against.
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="report-{first}-to-{last}.csv"'
        out = csv.writer(response)
        out.writerow(["Day", "Admitted", "Discharged", "Died", "Census", "OPD visits", *Charge.Source.labels, "Revenue total", "Collected"])
        for r in rows:
            out.writerow([r["day"], r["admitted"], r["discharged"], r["died"], r["census"], r["visits"], *r["revenue_cells"],
                          r["revenue_total"], r["collected"]])
        out.writerow(["Total", totals["admitted"], totals["discharged"], totals["died"], patient_days, totals["visits"],
                      *revenue_by_source, totals["revenue_total"], totals["collected"]])
        AuditEvent.record(request, "billing.reports.export", hospital)
        return response
    AuditEvent.record(request, "billing.reports.view", hospital)
    return render(request, "billing/reports.html", {
        "first": first, "last": last, "rows": rows, "sources": Charge.Source.labels, "beds": beds,
        "totals": totals, "revenue_by_source": revenue_by_source,
        "patient_days": patient_days,
        "occupancy": round(100 * patient_days / (beds * len(rows))) if beds else None,
        "alos": round(sum(lengths) / len(lengths), 1) if lengths else None,
        "by_department": sorted(by_department.items()),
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
