from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from hospitals.models import Hospital


class Charge(models.Model):
    """One billable line, posted by the module that did the work at that moment's tariff, so a later
    price change never alters it. Belongs to exactly one OPD visit or admission (what an invoice will
    group). Never edited or deleted: it is cancelled with a reason — on its own when the work it
    charges for is cancelled (visit, lab test), or by billing staff. Billing staff also post services
    no module charges for, and discounts: a discount stores a positive price and counts negative."""

    class Source(models.TextChoices):
        CONSULTATION = "consultation", "OPD consultation"
        BED = "bed", "Bed nights"
        LAB = "lab", "Lab test"
        PHARMACY = "pharmacy", "Pharmacy"
        SERVICE = "service", "Service"
        DISCOUNT = "discount", "Discount"

    CANCEL_FIELDS = {"cancelled_by", "cancelled_at", "cancel_reason"}

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="charges")
    invoice = models.ForeignKey("Invoice", on_delete=models.PROTECT, null=True, blank=True, related_name="charges")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="charges")
    visit = models.ForeignKey("opd.Visit", on_delete=models.PROTECT, null=True, blank=True, related_name="charges")
    admission = models.ForeignKey("ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="charges")
    source = models.CharField(max_length=12, choices=Source.choices)
    description = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    # the work charged for, where it is one row: one charge per lab test, one per dispensed movement
    lab_item = models.OneToOneField("lab.LabOrderItem", on_delete=models.PROTECT, null=True, blank=True, related_name="charge")
    stock_movement = models.OneToOneField("pharmacy.StockMovement", on_delete=models.PROTECT, null=True, blank=True, related_name="charge")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.CheckConstraint(condition=Q(visit__isnull=False, admission__isnull=True) | Q(visit__isnull=True, admission__isnull=False),
                                   name="charge_for_visit_or_admission"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="charge_quantity_positive"),
            models.CheckConstraint(condition=Q(unit_price__gte=0), name="charge_unit_price_not_negative"),
            models.UniqueConstraint(fields=["visit"], condition=Q(source="consultation"), name="one_consultation_charge_per_visit"),
        ]

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if self.pk is not None and not (fields and set(fields) <= self.CANCEL_FIELDS):
            raise ValueError("Charges cannot be edited; cancel it instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Charges cannot be deleted; cancel it instead.")

    @property
    def amount(self):
        amount = self.quantity * self.unit_price
        return -amount if self.source == self.Source.DISCOUNT else amount


class Service(models.Model):
    """A service no module charges for (registration fee, dressing, ECG) with the hospital's fixed price.
    Picking it on a bill copies name and price into the charge, like every other tariff."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="services")
    name = models.CharField(max_length=200)
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["hospital", "name"], name="service_name_unique_per_hospital"),
            models.CheckConstraint(condition=Q(price__gte=0), name="service_price_not_negative"),
        ]

    def __str__(self):
        return self.name


# Posting. Each runs inside the caller's transaction, so the work and its charge commit together.
# A tariff of 0 means "not charged": no line is written.

def charge_visit(visit, user):
    department = visit.schedule.department
    if department.consultation_fee:
        Charge.objects.create(hospital_id=visit.hospital_id, patient_id=visit.patient_id, visit=visit, source=Charge.Source.CONSULTATION,
                              description=f"Consultation · {department} · {visit.schedule.doctor.user}", quantity=1,
                              unit_price=department.consultation_fee, created_by=user)


def charge_lab_order(lab_order, user):
    Charge.objects.bulk_create(
        Charge(hospital_id=lab_order.hospital_id, patient_id=lab_order.patient_id, visit_id=lab_order.visit_id,
               admission_id=lab_order.admission_id, source=Charge.Source.LAB, description=f"{item.test.code} · {item.test.name}",
               quantity=1, unit_price=item.test.price, lab_item=item, created_by=user)
        for item in lab_order.items.select_related("test") if item.test.price
    )


def charge_dispensing(movement, medicine, user):
    """An OPD prescription line bills the visit; an inpatient medication order bills the admission."""
    if medicine.unit_price:
        visit = movement.prescription_item.prescription.visit if movement.prescription_item_id else None
        admission = None if visit else movement.medication_order.admission
        Charge.objects.create(hospital_id=movement.hospital_id, patient_id=(visit or admission).patient_id, visit=visit, admission=admission,
                              source=Charge.Source.PHARMACY,
                              description=f"{medicine} · batch {movement.batch.batch_no}", quantity=-movement.quantity,
                              unit_price=medicine.unit_price, stock_movement=movement, created_by=user)


def bed_nights(admission, until=None):
    """[(ward, nights)] by midnight census: each night goes to the ward the patient was in at midnight
    (local time). A stay that crosses no midnight counts as one night in the last ward."""
    transfers = list(admission.transfers.select_related("from_bed__room__ward", "to_bed__room__ward"))
    beds = [transfers[0].from_bed if transfers else admission.bed] + [t.to_bed for t in transfers]
    starts = [admission.admitted_at] + [t.moved_at for t in transfers]
    ends = starts[1:] + [until or admission.discharged_at or timezone.now()]
    nights = {}
    for bed, start, end in zip(beds, starts, ends):
        ward = bed.room.ward
        nights[ward] = nights.get(ward, 0) + (timezone.localdate(end) - timezone.localdate(start)).days
    if not any(nights.values()):
        nights[beds[-1].room.ward] = 1
    return [(ward, n) for ward, n in nights.items() if n > 0]


def charge_bed_nights(admission, user):
    """Posted once, at discharge, at the wards' rates of that day."""
    Charge.objects.bulk_create(
        Charge(hospital_id=admission.hospital_id, patient_id=admission.patient_id, admission=admission, source=Charge.Source.BED,
               description=f"Bed · {ward}", quantity=n, unit_price=ward.bed_day_rate, created_by=user)
        for ward, n in bed_nights(admission) if ward.bed_day_rate
    )


def cancel_charges(charges, user, reason):
    # ponytail: queryset update skips Charge.save's guard; it only ever writes the cancel fields
    charges.filter(cancelled_at__isnull=True).update(cancelled_by=user, cancelled_at=timezone.now(), cancel_reason=reason[:200])


class AppendOnly(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError(f"{self._meta.verbose_name} cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(f"{self._meta.verbose_name} cannot be deleted.")


def one_owner(name):
    return models.CheckConstraint(condition=Q(visit__isnull=False, admission__isnull=True) | Q(visit__isnull=True, admission__isnull=False),
                                  name=name)


class Invoice(AppendOnly):
    """The charges of one visit or admission not yet invoiced, frozen at issue: the charges point at it
    and `total` is the sum at that moment. A charge cancelled later stays on the invoice (marked) and
    shows up as credit on the account, settled by a refund."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="invoices")
    number = models.PositiveIntegerField()
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="invoices")
    visit = models.ForeignKey("opd.Visit", on_delete=models.PROTECT, null=True, blank=True, related_name="invoices")
    admission = models.ForeignKey("ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="invoices")
    total = models.DecimalField(max_digits=12, decimal_places=2)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            one_owner("invoice_for_visit_or_admission"),
            models.UniqueConstraint(fields=["hospital", "number"], name="invoice_number_unique_per_hospital"),
        ]


class CreditNote(AppendOnly):
    """Voids one invoice. The invoice's charges are released to be invoiced again (corrected), so the
    credit note keeps a frozen copy of the lines it reversed. The account balance never depended on
    invoices, so voiding moves no money."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="credit_notes")
    number = models.PositiveIntegerField()
    invoice = models.OneToOneField(Invoice, on_delete=models.PROTECT, related_name="credit_note")
    reason = models.CharField(max_length=200)
    lines = models.JSONField()  # [{"item", "quantity", "unit_price", "amount", "cancelled"}] as on the invoice
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["number"]
        constraints = [models.UniqueConstraint(fields=["hospital", "number"], name="credit_note_number_unique_per_hospital")]


class Payment(AppendOnly):
    """Money in (payment, or deposit while a stay is open) or out (refund) on one visit or admission.
    `amount` is always positive; `signed` gives the cash direction. A mistake is put right by a refund."""

    class Kind(models.TextChoices):
        PAYMENT = "payment", "Payment"
        DEPOSIT = "deposit", "Deposit"
        REFUND = "refund", "Refund"

    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        CARD = "card", "Card"
        BANK = "bank", "Bank transfer"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="payments")
    number = models.PositiveIntegerField()  # receipt number, 1, 2, ... per hospital
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="payments")
    visit = models.ForeignKey("opd.Visit", on_delete=models.PROTECT, null=True, blank=True, related_name="payments")
    admission = models.ForeignKey("ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="payments")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    method = models.CharField(max_length=8, choices=Method.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    note = models.CharField(max_length=200, blank=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["received_at", "pk"]
        constraints = [
            one_owner("payment_for_visit_or_admission"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="payment_amount_positive"),
            models.UniqueConstraint(fields=["hospital", "number"], name="receipt_number_unique_per_hospital"),
        ]

    @property
    def signed(self):
        return -self.amount if self.kind == self.Kind.REFUND else self.amount


class TillClose(AppendOnly):
    """A cashier closes their shift: the cash they count against the cash the system expects (the opening
    float plus their cash payments and deposits minus cash refunds since their previous close). Append-only
    except the supervisor's sign-off; a wrong count is explained by the next close."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="till_closes")
    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    opened_at = models.DateTimeField(null=True, blank=True)  # the previous close; empty for the first one
    closed_at = models.DateTimeField()
    opening_float = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    expected = models.DecimalField(max_digits=12, decimal_places=2)  # opening float + net cash taken
    counted = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=200, blank=True)  # required when counted != expected
    # a difference above Hospital.till_signoff_above needs a billing officer or admin other than the cashier
    needs_signoff = models.BooleanField(default=False)
    signed_off_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    signed_off_at = models.DateTimeField(null=True, blank=True)

    SIGNOFF_FIELDS = {"signed_off_by", "signed_off_at"}

    class Meta:
        ordering = ["-closed_at", "-pk"]

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if self.pk is not None and fields and set(fields) <= self.SIGNOFF_FIELDS:
            return models.Model.save(self, *args, **kwargs)
        return super().save(*args, **kwargs)

    @property
    def difference(self):
        return self.counted - self.expected

    @property
    def awaiting_signoff(self):
        return self.needs_signoff and self.signed_off_at is None


def till_expected(hospital, cashier, since, until):
    """Cash taken by `cashier` in (since, until]: payments and deposits minus refunds."""
    cash = Payment.objects.filter(hospital=hospital, received_by=cashier, method=Payment.Method.CASH, received_at__lte=until)
    if since:
        cash = cash.filter(received_at__gt=since)
    return sum((p.signed for p in cash), Decimal(0))


def next_number(model, hospital):
    """The hospital's next invoice or receipt number. Locks the hospital row, so call inside the transaction that saves it."""
    Hospital.objects.select_for_update().get(pk=hospital.pk)
    return (model.objects.filter(hospital=hospital).aggregate(n=models.Max("number"))["n"] or 0) + 1


def is_open_stay(owner):
    return owner._meta.model_name == "admission" and owner.discharged_at is None


def statement(owner):
    """The account of a visit or admission: charges, payments and balance (positive = patient owes).
    An open stay's bed nights are not posted yet; they are added as `pending` at today's ward rates —
    the IPD running bill."""
    charges = list(owner.charges.select_related("invoice", "cancelled_by"))
    payments = list(owner.payments.select_related("received_by"))
    pending = [(ward, n, ward.bed_day_rate, n * ward.bed_day_rate) for ward, n in bed_nights(owner) if ward.bed_day_rate] if is_open_stay(owner) else []
    charged = sum((c.amount for c in charges if c.cancelled_at is None), Decimal(0)) + sum((p[3] for p in pending), Decimal(0))
    paid = sum((p.signed for p in payments), Decimal(0))
    return {"charges": charges, "payments": payments, "pending": pending, "charged": charged, "paid": paid, "balance": charged - paid, "credit": paid - charged}
