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
