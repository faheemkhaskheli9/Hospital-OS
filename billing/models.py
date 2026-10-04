from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from hospitals.models import Hospital


class Charge(models.Model):
    """One billable line, posted by the module that did the work at that moment's tariff, so a later
    price change never alters it. Belongs to exactly one OPD visit or admission (what an invoice will
    group). Never edited or deleted: it is cancelled with a reason — on its own when the work it
    charges for is cancelled (visit, lab test)."""

    class Source(models.TextChoices):
        CONSULTATION = "consultation", "OPD consultation"
        BED = "bed", "Bed nights"
        LAB = "lab", "Lab test"
        PHARMACY = "pharmacy", "Pharmacy"

    CANCEL_FIELDS = {"cancelled_by", "cancelled_at", "cancel_reason"}

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="charges")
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
        return self.quantity * self.unit_price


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
    if medicine.unit_price:
        visit = movement.prescription_item.prescription.visit
        Charge.objects.create(hospital_id=movement.hospital_id, patient_id=visit.patient_id, visit=visit, source=Charge.Source.PHARMACY,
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
