from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

from hospitals.models import Hospital, Membership
from opd.models import Vitals


class Ward(models.Model):
    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="wards")
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    # tariff per night (midnight census), set on /billing/tariffs/; 0 = not charged
    bed_day_rate = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["hospital", "name"], name="unique_ward_per_hospital")]

    def __str__(self):
        return self.name


class Room(models.Model):
    """A room or open bay inside a ward."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="rooms")
    ward = models.ForeignKey(Ward, on_delete=models.PROTECT, related_name="rooms")
    name = models.CharField(max_length=50)

    class Meta:
        ordering = ["ward__name", "name"]
        constraints = [models.UniqueConstraint(fields=["ward", "name"], name="unique_room_per_ward")]

    def __str__(self):
        return f"{self.ward} · {self.name}"


class Bed(models.Model):
    """Beds are never deleted (admissions point at them); a broken or retired bed goes out of service.
    Occupancy is not a status here: it comes from the bed's open admission."""

    class Status(models.TextChoices):
        AVAILABLE = "available", "Available"
        CLEANING = "cleaning", "Cleaning"
        OUT_OF_SERVICE = "out_of_service", "Out of service"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="beds")
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="beds")
    label = models.CharField(max_length=20)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.AVAILABLE)

    class Meta:
        ordering = ["room__ward__name", "room__name", "label"]
        constraints = [models.UniqueConstraint(fields=["room", "label"], name="unique_bed_per_room")]

    def __str__(self):
        return f"{self.room} · {self.label}"


class Admission(models.Model):
    """One inpatient stay. `bed` is the current bed (moves are kept in `Transfer`); open while
    `discharged_at` is empty. Never deleted, and only the bed and discharge fields change after admission."""

    class Outcome(models.TextChoices):
        RECOVERED = "recovered", "Recovered / improved"
        REFERRED = "referred", "Referred to another facility"
        LAMA = "lama", "Left against medical advice"
        DIED = "died", "Died"

    DISCHARGE_FIELDS = ["outcome", "final_diagnosis", "hospital_course", "discharge_medications", "follow_up", "discharged_by", "discharged_at"]

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="admissions")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="admissions")
    bed = models.ForeignKey(Bed, on_delete=models.PROTECT, related_name="admissions")
    doctor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="admissions", verbose_name="attending doctor")
    reason = models.TextField("reason for admission")
    admitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    admitted_at = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=16, choices=Outcome.choices, blank=True)
    final_diagnosis = models.TextField(blank=True)
    hospital_course = models.TextField("course in hospital", blank=True)
    discharge_medications = models.TextField("medications on discharge", blank=True)
    follow_up = models.TextField("follow-up instructions", blank=True)
    discharged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    discharged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-admitted_at"]
        # The database itself refuses a second open stay for a patient or a second patient in a bed.
        constraints = [
            models.UniqueConstraint(fields=["patient"], condition=models.Q(discharged_at__isnull=True), name="one_open_admission_per_patient"),
            models.UniqueConstraint(fields=["bed"], condition=models.Q(discharged_at__isnull=True), name="one_open_admission_per_bed"),
        ]

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if self.pk is not None and not (fields and set(fields) <= {"bed", *self.DISCHARGE_FIELDS}):
            raise ValueError("An admission only changes its bed (transfer) or its discharge fields.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Admissions are never deleted.")


class Transfer(models.Model):
    """A bed move during an admission. Append-only."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="+")
    admission = models.ForeignKey(Admission, on_delete=models.PROTECT, related_name="transfers")
    from_bed = models.ForeignKey(Bed, on_delete=models.PROTECT, related_name="+")
    to_bed = models.ForeignKey(Bed, on_delete=models.PROTECT, related_name="+")
    moved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    moved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Transfers are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Transfers are append-only.")


class NursingEntry(Vitals):
    """One row of an admission's nursing chart: a set of vitals, a note, or both. Append-only;
    a mistake is put right by a later entry that says so."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="+")
    admission = models.ForeignKey(Admission, on_delete=models.PROTECT, related_name="nursing_entries")
    note = models.TextField(blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Nursing chart entries are append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Nursing chart entries are append-only.")
