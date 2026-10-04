from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models

from hospitals.models import Hospital


class Patient(models.Model):
    class Sex(models.TextChoices):
        MALE = "M", "Male"
        FEMALE = "F", "Female"
        OTHER = "O", "Other"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="patients")
    mrn = models.CharField("MRN", max_length=20, editable=False)
    full_name = models.CharField(max_length=200)
    sex = models.CharField(max_length=1, choices=Sex.choices)
    date_of_birth = models.DateField(null=True, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    cnic = models.CharField(
        "CNIC", max_length=15, blank=True,
        validators=[RegexValidator(r"^\d{5}-\d{7}-\d$", "Format: 12345-1234567-1")],
    )
    address = models.TextField(blank=True)
    registered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    registered_at = models.DateTimeField(auto_now_add=True)
    # "No known allergies" was asked and confirmed; cleared when an allergy is recorded
    nkda_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    nkda_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-registered_at"]
        constraints = [models.UniqueConstraint(fields=["hospital", "mrn"], name="unique_mrn_per_hospital")]

    def __str__(self):
        return f"{self.mrn} {self.full_name}"

    @property
    def active_allergies(self):
        return self.allergies.filter(removed_at__isnull=True)

    def allergy_matches(self, *names):
        """Active allergies whose substance appears in any of `names` (case-insensitive)."""
        # ponytail: substring match on free text; a drug-class map (penicillin -> amoxicillin) is the upgrade
        names = [n.lower() for n in names if n]
        return [a for a in self.active_allergies if any(a.substance.lower() in n for n in names)]


class Allergy(models.Model):
    """A recorded allergy. Never edited or deleted: one entered in error, or no longer true, is
    removed with a reason and stays on record."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="+")
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="allergies")
    substance = models.CharField(max_length=100, help_text="Medicine or substance, e.g. Penicillin")
    reaction = models.CharField(max_length=200, blank=True, help_text="e.g. rash, anaphylaxis")
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)
    removed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    removed_at = models.DateTimeField(null=True, blank=True)
    remove_reason = models.CharField(max_length=200, blank=True)

    REMOVE_FIELDS = {"removed_by", "removed_at", "remove_reason"}

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        fields = set(kwargs.get("update_fields") or ())
        if self.pk is not None and not (fields and fields <= self.REMOVE_FIELDS):
            raise ValueError("Allergies cannot be edited; remove it with a reason and record a new one.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Allergies cannot be deleted; remove it with a reason instead.")

    def __str__(self):
        return f"{self.substance} ({self.reaction})" if self.reaction else self.substance
