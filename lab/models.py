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
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["hospital", "code"], name="unique_lab_test_code_per_hospital"),
            models.CheckConstraint(condition=Q(ref_low__isnull=True) | Q(ref_high__isnull=True) | Q(ref_low__lte=models.F("ref_high")),
                                   name="lab_test_ref_low_not_above_high"),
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
