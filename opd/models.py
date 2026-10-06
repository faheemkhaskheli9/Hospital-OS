from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from hospitals.models import Hospital, Membership


class Department(models.Model):
    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="departments")
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    # tariff, set on /billing/tariffs/; 0 = not charged
    consultation_fee = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[MinValueValidator(0)])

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


class DoctorLeave(models.Model):
    """Dates a doctor does not sit (leave), or with no doctor, dates the whole OPD is closed (holiday).
    New bookings on these dates are refused; visits already booked stay for reception to rebook."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="doctor_leaves")
    doctor = models.ForeignKey(Membership, on_delete=models.PROTECT, null=True, blank=True, related_name="leaves",
                               help_text="Leave empty for a holiday that closes every sitting.")
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(max_length=200)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_date"]
        constraints = [models.CheckConstraint(condition=models.Q(end_date__gte=models.F("start_date")), name="leave_ends_on_or_after_start")]

    def __str__(self):
        who = self.doctor.user if self.doctor_id else "All doctors"
        return f"{who} off {self.start_date:%d %b %Y}–{self.end_date:%d %b %Y}: {self.reason}"

    @classmethod
    def covering(cls, schedule, date):
        """The leave or holiday that closes this sitting on this date, if any."""
        return cls.objects.filter(
            models.Q(doctor=schedule.doctor_id) | models.Q(doctor__isnull=True),
            hospital=schedule.hospital_id, start_date__lte=date, end_date__gte=date,
        ).first()

    def waiting_visits(self):
        """Visits still waiting on the covered dates — patients reception has to rebook."""
        visits = Visit.objects.filter(hospital=self.hospital_id, date__range=(self.start_date, self.end_date), status=Visit.Status.WAITING)
        return visits.filter(schedule__doctor=self.doctor_id) if self.doctor_id else visits

    @classmethod
    def flag(cls, visits):
        """Set `.leave` on each waiting visit whose date is closed by its doctor's leave or a holiday
        (None otherwise), so the queue and patient page show whom to rebook. One query for the lot."""
        visits = list(visits)
        waiting = [v for v in visits if v.status == Visit.Status.WAITING]
        leaves = list(cls.objects.filter(
            hospital=waiting[0].hospital_id, start_date__lte=max(v.date for v in waiting), end_date__gte=min(v.date for v in waiting),
        )) if waiting else []
        for v in visits:
            v.leave = next((leave for leave in leaves if v.status == Visit.Status.WAITING and leave.start_date <= v.date <= leave.end_date
                            and leave.doctor_id in (None, v.schedule.doctor_id)), None)
        return visits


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
    # set when the doctor calls the token in; a waiting visit with it set is "in consultation"
    called_at = models.DateTimeField(null=True, blank=True, editable=False)
    booked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    booked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "schedule__start_time", "token"]
        constraints = [models.UniqueConstraint(fields=["schedule", "date", "token"], name="unique_token_per_sitting_date")]

    def __str__(self):
        return f"Token {self.token} · {self.date}"


class Vitals(models.Model):
    """Vital signs, all optional and range-checked; shared by OPD consultations and IPD nursing charts."""

    VITAL_FIELDS = ["bp_systolic", "bp_diastolic", "pulse", "temperature_c", "resp_rate", "spo2", "weight_kg"]

    bp_systolic = models.PositiveSmallIntegerField("BP systolic (mmHg)", null=True, blank=True, validators=[MinValueValidator(40), MaxValueValidator(300)])
    bp_diastolic = models.PositiveSmallIntegerField("BP diastolic (mmHg)", null=True, blank=True, validators=[MinValueValidator(20), MaxValueValidator(200)])
    pulse = models.PositiveSmallIntegerField("Pulse (/min)", null=True, blank=True, validators=[MinValueValidator(20), MaxValueValidator(250)])
    temperature_c = models.DecimalField("Temperature (°C)", max_digits=3, decimal_places=1, null=True, blank=True, validators=[MinValueValidator(30), MaxValueValidator(45)])
    resp_rate = models.PositiveSmallIntegerField("Respiratory rate (/min)", null=True, blank=True, validators=[MinValueValidator(4), MaxValueValidator(80)])
    spo2 = models.PositiveSmallIntegerField("SpO₂ (%)", null=True, blank=True, validators=[MinValueValidator(50), MaxValueValidator(100)])
    weight_kg = models.DecimalField("Weight (kg)", max_digits=4, decimal_places=1, null=True, blank=True, validators=[MinValueValidator(Decimal("0.2")), MaxValueValidator(400)])

    # Adult reference ranges (low, high), inclusive; None = no bound. Weight has no "normal".
    NORMAL_RANGES = {
        "bp_systolic": (90, 139),
        "bp_diastolic": (60, 89),
        "pulse": (60, 100),
        "temperature_c": (Decimal("36.0"), Decimal("37.9")),
        "resp_rate": (12, 20),
        "spo2": (95, None),
    }
    # Under 16: Royal Children's Hospital Melbourne "Acceptable ranges for physiological variables"
    # (rch.org.au clinical guideline). (from age in months, systolic BP, pulse, respiratory rate); each row
    # holds until the next. The table gives no diastolic, so a child's diastolic is not flagged.
    CHILD_RANGES = [
        (0, (60, 95), (120, 170), (25, 60)),
        (3, (60, 105), (115, 170), (25, 60)),
        (6, (75, 105), (110, 170), (20, 55)),
        (12, (70, 105), (105, 150), (20, 45)),
        (24, (70, 105), (95, 150), (20, 40)),
        (48, (75, 110), (80, 150), (17, 30)),
        (72, (80, 115), (75, 140), (16, 30)),
        (96, (80, 115), (70, 130), (16, 30)),
        (120, (85, 120), (60, 130), (15, 25)),
        (144, (90, 120), (65, 120), (15, 25)),
        (168, (90, 125), (60, 115), (14, 25)),
    ]
    ADULT_FROM_MONTHS = 192

    class Meta:
        abstract = True

    def vitals_subject(self):
        """(patient, date of the reading) for age-banded ranges; (None, None) → adult ranges."""
        return None, None

    @property
    def age_months(self):
        """Patient's age in whole months on the day of the reading; None without a usable date of birth."""
        patient, day = self.vitals_subject()
        dob = patient.date_of_birth if patient else None
        if dob is None or day is None or dob > day:
            return None
        return (day.year - dob.year) * 12 + day.month - dob.month - (day.day < dob.day)

    def normal_ranges(self):
        months = self.age_months
        if months is None or months >= self.ADULT_FROM_MONTHS:
            return self.NORMAL_RANGES
        _, systolic, pulse, resp = next(r for r in reversed(self.CHILD_RANGES) if months >= r[0])
        return {**self.NORMAL_RANGES, "bp_systolic": systolic, "bp_diastolic": (None, None), "pulse": pulse, "resp_rate": resp}

    @property
    def vital_range_label(self):
        """Which reference range the flags use, for the legend."""
        months = self.age_months
        if months is None:
            return "adult (no date of birth)"
        if months >= self.ADULT_FROM_MONTHS:
            return "adult"
        return f"age {months} months" if months < 24 else f"age {months // 12} years"

    @property
    def vital_flags(self):
        """{field: "H" | "L"} for each recorded vital outside the reference range for the patient's age."""
        flags = {}
        for field, (low, high) in self.normal_ranges().items():
            value = getattr(self, field)
            if value is None:
                continue
            if low is not None and value < low:
                flags[field] = "L"
            elif high is not None and value > high:
                flags[field] = "H"
        return flags


class Consultation(Vitals):
    """One entry of a visit's consultation record. Append-only: a correction is a new entry that
    points at the one it replaces (`corrects`), so what was written before stays readable."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="consultations")
    visit = models.ForeignKey(Visit, on_delete=models.PROTECT, related_name="consultations")
    corrects = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, editable=False, related_name="corrected_by")
    correction_reason = models.CharField(max_length=200, blank=True)
    complaint =models.TextField("Presenting complaint")
    diagnosis = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    written_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    written_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["visit"], condition=models.Q(corrects__isnull=True), name="one_original_consultation_per_visit")]

    def vitals_subject(self):
        visit = getattr(self, "visit", None)  # None on an entry not tied to a visit yet
        return (visit.patient, visit.date) if visit else (None, None)

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Consultation entries are append-only; add a correction instead.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Consultation entries are append-only; add a correction instead.")


class Prescription(models.Model):
    """Medicines ordered at one visit. Never edited: a wrong prescription is cancelled (with a reason)
    and a new one written, so what the patient may already hold or have bought stays on record."""

    hospital = models.ForeignKey(Hospital, on_delete=models.PROTECT, related_name="prescriptions")
    visit = models.ForeignKey(Visit, on_delete=models.PROTECT, related_name="prescriptions")
    written_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    written_at = models.DateTimeField(auto_now_add=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=200, blank=True)
    # the allergy banner when the prescription was written, so a reprint shows what the doctor saw
    allergy_status = models.TextField(blank=True, editable=False)

    CANCEL_FIELDS = {"cancelled_by", "cancelled_at", "cancel_reason"}

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        # The only change allowed after writing is the one-time cancellation.
        fields = set(kwargs.get("update_fields") or ())
        if self.pk is not None and not (fields and fields <= self.CANCEL_FIELDS):
            raise ValueError("Prescriptions cannot be edited; cancel it and write a new one.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Prescriptions cannot be deleted; cancel it instead.")


class PrescriptionItem(models.Model):
    class Frequency(models.TextChoices):
        OD = "OD", "Once daily (OD)"
        BD = "BD", "Twice daily (BD)"
        TDS = "TDS", "Three times daily (TDS)"
        QID = "QID", "Four times daily (QID)"
        HS = "HS", "At bedtime (HS)"
        SOS = "SOS", "When needed (SOS)"
        STAT = "STAT", "Once, now (STAT)"

    prescription = models.ForeignKey(Prescription, on_delete=models.PROTECT, related_name="items")
    # ponytail: free-text medicine until the pharmacy catalogue (M5) exists; link it to a catalogue row then
    medicine = models.CharField(max_length=150)
    dose = models.CharField(max_length=60, help_text="e.g. 500 mg, 1 tab, 5 ml")
    frequency = models.CharField(max_length=4, choices=Frequency.choices)
    duration_days = models.PositiveSmallIntegerField("Days", validators=[MinValueValidator(1), MaxValueValidator(365)])
    instructions = models.CharField(max_length=200, blank=True, help_text="e.g. after meals")

    class Meta:
        ordering = ["pk"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Prescription items cannot be edited.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Prescription items cannot be deleted.")
