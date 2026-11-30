from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from hospitals.models import Hospital


class LabTest(models.Model):
    """One orderable test in a hospital's catalogue. A numeric test has a reference range (either end
    may be open, e.g. cholesterol < 200); a qualitative one has reference text (e.g. "Negative").
    Never deleted (orders will point at it): a retired test is deactivated."""

    class Sample(models.TextChoices):
        BLOOD = "blood", "Blood"
        SERUM = "serum", "Serum"
        URINE = "urine", "Urine"
        STOOL = "stool", "Stool"
        SWAB = "swab", "Swab"
        CSF = "csf", "CSF"
        OTHER = "other", "Other"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="lab_tests")
    code = models.CharField(max_length=20, help_text="Short code, e.g. HB, FBS.")
    name = models.CharField(max_length=100)
    sample = models.CharField(max_length=10, choices=Sample.choices)
    unit = models.CharField(max_length=20, blank=True, help_text="e.g. g/dL, mg/dL")
    ref_low = models.DecimalField("reference low", max_digits=10, decimal_places=3, null=True, blank=True)
    ref_high = models.DecimalField("reference high", max_digits=10, decimal_places=3, null=True, blank=True)
    ref_text = models.CharField("reference (text)", max_length=100, blank=True,
                                help_text="For tests without a numeric range, e.g. Negative.")
    # panic limits: a result at or beyond one must reach a doctor at once (see /lab/critical/)
    crit_low = models.DecimalField("critical low", max_digits=10, decimal_places=3, null=True, blank=True,
                                   help_text="A result at or below this is critical.")
    crit_high = models.DecimalField("critical high", max_digits=10, decimal_places=3, null=True, blank=True,
                                    help_text="A result at or above this is critical.")
    is_active = models.BooleanField(default=True)
    # tariff, set on /billing/tariffs/; 0 = not charged
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["hospital", "code"], name="unique_lab_test_code_per_hospital"),
            models.CheckConstraint(condition=Q(ref_low__isnull=True) | Q(ref_high__isnull=True) | Q(ref_low__lte=models.F("ref_high")),
                                   name="lab_test_ref_low_not_above_high"),
            models.CheckConstraint(condition=Q(crit_low__isnull=True) | Q(crit_high__isnull=True) | Q(crit_low__lt=models.F("crit_high")),
                                   name="lab_test_crit_low_below_high"),
        ]

    def __str__(self):
        return f"{self.code} · {self.name}"

    @property
    def reference(self):
        """The range as printed on a report: "13.5–17.5 g/dL", "< 200 mg/dL", "Negative"."""
        fmt = lambda d: f"{d.normalize():f}"  # 13.500 -> 13.5
        unit = f" {self.unit}" if self.unit else ""
        if self.ref_low is not None and self.ref_high is not None:
            return f"{fmt(self.ref_low)}–{fmt(self.ref_high)}{unit}"
        if self.ref_low is not None:
            return f"≥ {fmt(self.ref_low)}{unit}"
        if self.ref_high is not None:
            return f"≤ {fmt(self.ref_high)}{unit}"
        return self.ref_text


class LabOrder(models.Model):
    """Tests a doctor orders at one OPD visit or during one admission (exactly one of the two).
    Never edited or deleted; each test is tracked on its own `LabOrderItem`."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="lab_orders")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="lab_orders")
    visit = models.ForeignKey("opd.Visit", on_delete=models.PROTECT, null=True, blank=True, related_name="lab_orders")
    admission = models.ForeignKey("ipd.Admission", on_delete=models.PROTECT, null=True, blank=True, related_name="lab_orders")
    clinical_note = models.CharField(max_length=200, blank=True, help_text="Relevant history for the lab, e.g. fasting, on warfarin.")
    ordered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    ordered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-ordered_at"]
        constraints = [models.CheckConstraint(
            condition=Q(visit__isnull=False, admission__isnull=True) | Q(visit__isnull=True, admission__isnull=False),
            name="lab_order_from_visit_or_admission",
        )]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Lab orders cannot be edited; cancel its tests instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Lab orders cannot be deleted; cancel its tests instead.")


class LabOrderItem(models.Model):
    """One test of an order and its sample's path: ordered → collected → received in lab → reported.
    The result copies the unit and reference range it was read against, so a later catalogue edit
    never changes an issued report. Once reported or cancelled, it never changes again."""

    class Status(models.TextChoices):
        ORDERED = "ordered", "Ordered"
        COLLECTED = "collected", "Sample collected"
        RECEIVED = "received", "Received in lab"
        REPORTED = "reported", "Reported"
        CANCELLED = "cancelled", "Cancelled"

    OPEN = (Status.ORDERED, Status.COLLECTED, Status.RECEIVED)
    WORKFLOW_FIELDS = {
        "status", "collected_by", "collected_at", "received_by", "received_at",
        "result_value", "result_text", "unit", "ref_low", "ref_high", "ref_text", "crit_low", "crit_high",
        "reported_by", "reported_at", "cancelled_by", "cancelled_at", "cancel_reason", "critical_ack_by", "critical_ack_at",
    }

    order = models.ForeignKey(LabOrder, on_delete=models.PROTECT, related_name="items")
    test = models.ForeignKey(LabTest, on_delete=models.PROTECT, related_name="order_items")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ORDERED)
    collected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    collected_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    received_at = models.DateTimeField(null=True, blank=True)
    result_value = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    result_text = models.CharField(max_length=200, blank=True)
    unit = models.CharField(max_length=20, blank=True)
    ref_low = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    ref_high = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    ref_text = models.CharField(max_length=100, blank=True)
    crit_low = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    crit_high = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    reported_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=200, blank=True)
    # a doctor or nurse who has seen a critical result; cleared when the result is amended
    critical_ack_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    critical_ack_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if self.pk is not None and not (fields and set(fields) <= self.WORKFLOW_FIELDS):
            raise ValueError("A lab order item only changes through its workflow steps.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Lab order items cannot be deleted; cancel it instead.")

    @property
    def result(self):
        """"5.2 mmol/L", "Positive", or both: "12 /hpf Few pus cells"."""
        value = f"{self.result_value.normalize():f} {self.unit}".strip() if self.result_value is not None else ""
        return f"{value} {self.result_text}".strip()

    @property
    def reference(self):
        """The copied range, formatted like `LabTest.reference`."""
        return LabTest(unit=self.unit, ref_low=self.ref_low, ref_high=self.ref_high, ref_text=self.ref_text).reference

    @property
    def flag(self):
        """"LL" / "HH" at or beyond the copied critical limits, "L" / "H" outside the copied range, else ""."""
        if self.result_value is None:
            return ""
        if self.crit_low is not None and self.result_value <= self.crit_low:
            return "LL"
        if self.crit_high is not None and self.result_value >= self.crit_high:
            return "HH"
        if self.ref_low is not None and self.result_value < self.ref_low:
            return "L"
        if self.ref_high is not None and self.result_value > self.ref_high:
            return "H"
        return ""

    @property
    def is_critical(self):
        return self.flag in ("LL", "HH")


# Reported results at or beyond their copied critical limits that no doctor or nurse has acknowledged yet;
# the same rule as `LabOrderItem.flag`, in SQL.
UNACKNOWLEDGED_CRITICAL = Q(status=LabOrderItem.Status.REPORTED, critical_ack_at__isnull=True) & (
    Q(crit_low__isnull=False, result_value__lte=models.F("crit_low"))
    | Q(crit_high__isnull=False, result_value__gte=models.F("crit_high")))


class LabResultAmendment(models.Model):
    """A correction of a reported result. The item always holds the current result; each amendment
    keeps the result it replaced, with who changed it, when and why, so nothing issued is lost.
    Append-only: never edited or deleted."""

    item = models.ForeignKey(LabOrderItem, on_delete=models.PROTECT, related_name="amendments")
    previous_value = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    previous_text = models.CharField(max_length=200, blank=True)
    reason = models.CharField(max_length=200)
    amended_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    amended_at = models.DateTimeField(auto_now_add=True)
    # the ordering or attending doctor who has read the corrected result (see /lab/amended/)
    seen_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if self.pk is not None and not (fields and set(fields) <= {"seen_by", "seen_at"}):
            raise ValueError("Result amendments cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Result amendments cannot be deleted.")

    @property
    def previous(self):
        """The replaced result, formatted like `LabOrderItem.result`."""
        item = self.item
        return LabOrderItem(result_value=self.previous_value, result_text=self.previous_text, unit=item.unit).result


def unseen_amendments_for(hospital, user):
    """Amendments not yet read, on orders this user placed or on stays they attend now."""
    return LabResultAmendment.objects.filter(
        Q(item__order__ordered_by=user) | Q(item__order__admission__doctor__user=user),
        seen_at__isnull=True, item__order__hospital=hospital,
    )
