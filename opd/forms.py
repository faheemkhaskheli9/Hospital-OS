from django import forms

from hospitals.models import Membership

from .models import Department, DoctorSchedule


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
