from django.db import models

from hospitals.models import Hospital


class Ward(models.Model):
    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="wards")
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)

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
    """Beds are never deleted (admissions will point at them); a broken or retired bed goes out of service.
    Occupancy is not a status here: it will come from the bed's open admission."""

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
