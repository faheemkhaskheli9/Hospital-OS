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

    class Meta:
        ordering = ["-registered_at"]
        constraints = [models.UniqueConstraint(fields=["hospital", "mrn"], name="unique_mrn_per_hospital")]

    def __str__(self):
        return f"{self.mrn} {self.full_name}"
