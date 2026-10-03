from django.conf import settings
from django.db import models

from hospitals.models import Hospital, Membership


class Department(models.Model):
    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="departments")
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["hospital", "name"], name="unique_department_per_hospital")]

    def __str__(self):
        return self.name


class DoctorSchedule(models.Model):
    """One weekly OPD sitting: a doctor sees patients in a department on a weekday between two times."""

    class Weekday(models.IntegerChoices):  # matches date.weekday()
        MONDAY = 0, "Monday"
        TUESDAY = 1, "Tuesday"
        WEDNESDAY = 2, "Wednesday"
        THURSDAY = 3, "Thursday"
        FRIDAY = 4, "Friday"
        SATURDAY = 5, "Saturday"
        SUNDAY = 6, "Sunday"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="doctor_schedules")
    doctor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="schedules")
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="schedules")
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    start_time = models.TimeField()
    end_time = models.TimeField()
    slot_minutes = models.PositiveSmallIntegerField(default=15)

    class Meta:
        ordering = ["weekday", "start_time"]
        constraints = [models.CheckConstraint(condition=models.Q(end_time__gt=models.F("start_time")), name="schedule_ends_after_start")]

    def __str__(self):
        return f"{self.doctor.user} · {self.department} · {self.get_weekday_display()} {self.start_time:%H:%M}-{self.end_time:%H:%M}"

    @property
    def capacity(self):
        """Appointment slots in one sitting."""
        minutes = (self.end_time.hour * 60 + self.end_time.minute) - (self.start_time.hour * 60 + self.start_time.minute)
        return minutes // self.slot_minutes


class Visit(models.Model):
    """A patient's place in one sitting's queue on one date. Booked ahead (appointment) or at the
    counter on the day (walk-in); both draw from the same token sequence, so token order is queue order."""

    class Kind(models.TextChoices):
        APPOINTMENT = "appointment", "Appointment"
        WALK_IN = "walk_in", "Walk-in"

    class Status(models.TextChoices):
        WAITING = "waiting", "Waiting"
        SEEN = "seen", "Seen"
        CANCELLED = "cancelled", "Cancelled"

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="visits")
    patient = models.ForeignKey("patients.Patient", on_delete=models.PROTECT, related_name="visits")
    schedule = models.ForeignKey(DoctorSchedule, on_delete=models.PROTECT, related_name="visits")
    date = models.DateField()
    token = models.PositiveIntegerField(editable=False)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    booked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    booked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "schedule__start_time", "token"]
        constraints = [models.UniqueConstraint(fields=["schedule", "date", "token"], name="unique_token_per_sitting_date")]

    def __str__(self):
        return f"Token {self.token} · {self.date}"
