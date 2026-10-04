from datetime import timedelta

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from hospitals.models import Hospital

NEAR_EXPIRY_DAYS = 90


class Medicine(models.Model):
    """One stocked item in a hospital's formulary. Stock is counted in units of its form (tablets,
    bottles, vials). Never deleted (batches point at it): a retired medicine is deactivated."""

    class Form(models.TextChoices):
        TABLET = "tablet", "Tablet"
        CAPSULE = "capsule", "Capsule"
        SYRUP = "syrup", "Syrup"
        INJECTION = "injection", "Injection"
        INFUSION = "infusion", "Infusion"
        CREAM = "cream", "Cream / ointment"
        DROPS = "drops", "Drops"
        INHALER = "inhaler", "Inhaler"
        OTHER = "other", "Other"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="medicines")
    name = models.CharField(max_length=100, help_text="Generic name, e.g. Paracetamol.")
    strength = models.CharField(max_length=40, blank=True, help_text="e.g. 500 mg, 125 mg/5 mL")
    form = models.CharField(max_length=10, choices=Form.choices)
    reorder_level = models.PositiveIntegerField(default=0, help_text="Flag as low stock at or below this many usable units.")
    is_active = models.BooleanField(default=True)
    # tariff per unit dispensed, set on /billing/tariffs/; 0 = not charged
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["name", "strength"]
        constraints = [models.UniqueConstraint(fields=["hospital", "name", "strength", "form"], name="unique_medicine_per_hospital")]

    def __str__(self):
        return " ".join(filter(None, [self.name, self.strength, self.get_form_display()]))


class Batch(models.Model):
    """A manufacturer's batch of one medicine. The expiry date is the last usable day. The quantity on
    hand is not stored: it is the sum of the batch's stock movements. Never edited or deleted; a wrong
    batch is written off with an adjustment and received again."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="medicine_batches")
    medicine = models.ForeignKey(Medicine, on_delete=models.PROTECT, related_name="batches")
    batch_no = models.CharField("batch no.", max_length=40)
    expiry = models.DateField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["expiry", "pk"]
        constraints = [models.UniqueConstraint(fields=["medicine", "batch_no"], name="unique_batch_no_per_medicine")]

    def __str__(self):
        return f"{self.batch_no} (exp {self.expiry:%d %b %Y})"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Batches cannot be edited; write off and receive again.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Batches cannot be deleted.")

    @classmethod
    def with_balance(cls):
        return cls.objects.annotate(on_hand=Coalesce(Sum("movements__quantity"), 0))

    @property
    def is_expired(self):
        return self.expiry < timezone.localdate()

    @property
    def near_expiry(self):
        return not self.is_expired and self.expiry <= timezone.localdate() + timedelta(days=NEAR_EXPIRY_DAYS)

    def balance(self):
        return self.movements.aggregate(total=Coalesce(Sum("quantity"), 0))["total"]


class StockMovement(models.Model):
    """One line of a batch's stock ledger: positive in, negative out. Append-only — a mistake is put
    right by another movement, so the ledger always explains the balance."""

    class Kind(models.TextChoices):
        RECEIVED = "received", "Received"
        ADJUSTED = "adjusted", "Adjusted"
        DISPENSED = "dispensed", "Dispensed"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="stock_movements")
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT, related_name="movements")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    quantity = models.IntegerField()
    reason = models.CharField(max_length=200, blank=True, help_text="Supplier/invoice for a receipt; why, for an adjustment.")
    # set on dispensed movements only, exactly one: the OPD prescription line or the inpatient order the stock went out against
    prescription_item = models.ForeignKey("opd.PrescriptionItem", on_delete=models.PROTECT, null=True, blank=True, related_name="dispensings")
    medication_order = models.ForeignKey("ipd.MedicationOrder", on_delete=models.PROTECT, null=True, blank=True, related_name="dispensings")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(condition=~Q(quantity=0), name="stock_movement_not_zero"),
            models.CheckConstraint(condition=~Q(kind="received") | Q(quantity__gt=0), name="stock_received_is_positive"),
            models.CheckConstraint(condition=~Q(kind="dispensed") | Q(quantity__lt=0), name="stock_dispensed_is_negative"),
            models.CheckConstraint(condition=Q(kind="dispensed", prescription_item__isnull=False, medication_order__isnull=True)
                                   | Q(kind="dispensed", prescription_item__isnull=True, medication_order__isnull=False)
                                   | (~Q(kind="dispensed") & Q(prescription_item__isnull=True, medication_order__isnull=True)),
                                   name="stock_dispensed_has_one_source"),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Stock movements cannot be edited; add an adjustment instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Stock movements cannot be deleted; add an adjustment instead.")
