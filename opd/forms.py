from django import forms
from django.utils import timezone

from hospitals.models import Hospital, Membership

from .models import Consultation, Department, DoctorLeave, DoctorSchedule, Prescription, PrescriptionItem, Visit

# A blank row is skipped; at least one filled row is required.
PrescriptionItemFormSet = forms.inlineformset_factory(
    Prescription, PrescriptionItem, fields=["medicine", "dose", "frequency", "duration_days", "instructions"],
    extra=5, min_num=1, validate_min=True, can_delete=False,
)


class ConsultationForm(forms.ModelForm):
    # The entry the doctor was looking at; the view refuses the save if a newer one exists by then.
    based_on = forms.IntegerField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Consultation
        fields = ["bp_systolic", "bp_diastolic", "pulse", "temperature_c", "resp_rate", "spo2", "weight_kg",
                  "complaint", "diagnosis", "notes", "correction_reason"]
        widgets = {f: forms.Textarea(attrs={"rows": 3}) for f in ("complaint", "diagnosis", "notes")}
        help_texts = {"correction_reason": "Required when changing an earlier entry."}

    def clean(self):
        data = super().clean()
        if data.get("based_on") and not data.get("correction_reason", "").strip():
            self.add_error("correction_reason", "Say why the earlier entry is being corrected.")
        if not data.get("based_on"):
            data["correction_reason"] = ""
        return data


class VisitForm(forms.ModelForm):
    class Meta:
        model = Visit
        fields = ["schedule", "date", "kind"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}
        labels = {"schedule": "Sitting"}

    def __init__(self, *args, hospital, patient, **kwargs):
        super().__init__(*args, **kwargs)
        self.patient = patient
        self.fields["schedule"].queryset = DoctorSchedule.objects.select_related("doctor__user", "department").filter(
            hospital=hospital, doctor__is_active=True, department__is_active=True,
        ).order_by("weekday", "start_time")
        self.fields["date"].initial = timezone.localdate()

    def clean(self):
        data = super().clean()
        schedule, date, kind = data.get("schedule"), data.get("date"), data.get("kind")
        if not (schedule and date and kind):
            return data
        today = timezone.localdate()
        if date < today:
            raise forms.ValidationError("That date has passed.")
        if kind == Visit.Kind.WALK_IN and date != today:
            raise forms.ValidationError("A walk-in is for today; book an appointment for a later date.")
        if date.weekday() != schedule.weekday:
            raise forms.ValidationError(f"This sitting is on {schedule.get_weekday_display()}s; {date:%d %b %Y} is a {date:%A}.")
        leave = DoctorLeave.covering(schedule, date)
        if leave:
            raise forms.ValidationError(f"No OPD for this sitting on {date:%d %b %Y}: {leave}.")
        if Visit.objects.filter(patient=self.patient, schedule=schedule, date=date, status=Visit.Status.WAITING).exists():
            raise forms.ValidationError("This patient is already in that sitting's queue.")
        return data


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ["name"]

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.hospital = hospital

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Department.objects.filter(hospital=self.hospital, name__iexact=name).exists():
            raise forms.ValidationError("This hospital already has that department.")
        return name


class ScheduleForm(forms.ModelForm):
    class Meta:
        model = DoctorSchedule
        fields = ["doctor", "department", "weekday", "start_time", "end_time", "slot_minutes"]
        widgets = {"start_time": forms.TimeInput(attrs={"type": "time"}), "end_time": forms.TimeInput(attrs={"type": "time"})}

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.hospital = hospital
        # Choices come only from this hospital, so a forged id for another hospital's row is "not a valid choice".
        self.fields["doctor"].queryset = Membership.objects.select_related("user").filter(
            hospital=hospital, role=Membership.Role.DOCTOR, is_active=True,
        ).order_by("user__username")
        self.fields["doctor"].label_from_instance = lambda m: m.user.get_full_name() or m.user.get_username()
        self.fields["department"].queryset = Department.objects.filter(hospital=hospital, is_active=True)
        self.fields["slot_minutes"].min_value = 5

    def clean(self):
        data = super().clean()
        start, end, doctor = data.get("start_time"), data.get("end_time"), data.get("doctor")
        if start and end and end <= start:
            raise forms.ValidationError("End time must be after start time.")
        if start and end and doctor and data.get("weekday") is not None:
            clash = DoctorSchedule.objects.filter(
                hospital=self.hospital, doctor=doctor, weekday=data["weekday"], start_time__lt=end, end_time__gt=start,
            )
            if clash.exists():
                raise forms.ValidationError(f"Overlaps this doctor's sitting: {clash.first()}.")
        return data


class LeaveForm(forms.ModelForm):
    class Meta:
        model = DoctorLeave
        fields = ["doctor", "start_date", "end_date", "reason"]
        widgets = {"start_date": forms.DateInput(attrs={"type": "date"}), "end_date": forms.DateInput(attrs={"type": "date"})}
        labels = {"start_date": "From", "end_date": "To (inclusive)"}

    def __init__(self, *args, hospital, doctor=None, **kwargs):
        """With `doctor` (a doctor entering their own leave) the doctor is fixed and not a field."""
        super().__init__(*args, **kwargs)
        if doctor is not None:
            del self.fields["doctor"]
            self.instance.doctor = doctor
            return
        self.fields["doctor"].queryset = Membership.objects.select_related("user").filter(
            hospital=hospital, role=Membership.Role.DOCTOR, is_active=True,
        ).order_by("user__username")
        self.fields["doctor"].label_from_instance = lambda m: m.user.get_full_name() or m.user.get_username()
        self.fields["doctor"].empty_label = "All doctors (holiday)"

    def clean(self):
        data = super().clean()
        start, end = data.get("start_date"), data.get("end_date")
        if start and end and end < start:
            raise forms.ValidationError("The last day cannot be before the first.")
        if end and end < timezone.localdate():
            raise forms.ValidationError("Those dates have passed.")
        return data


class AllergyRecheckForm(forms.ModelForm):
    class Meta:
        model = Hospital
        fields = ["allergy_recheck_months"]
