from django import forms

from hospitals.models import Membership
from pharmacy.models import Medicine

from .models import Admission, Bed, MedicationAdministration, MedicationOrder, NursingEntry, Room, Ward


class WardForm(forms.ModelForm):
    class Meta:
        model = Ward
        fields = ["name"]
        labels = {"name": "Ward name"}

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.hospital = hospital

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Ward.objects.filter(hospital=self.hospital, name__iexact=name).exists():
            raise forms.ValidationError("This hospital already has that ward.")
        return name


class RoomForm(forms.ModelForm):
    class Meta:
        model = Room
        fields = ["ward", "name"]
        labels = {"name": "Room / bay"}

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        # Only this hospital's active wards, so a forged id is "not a valid choice".
        self.fields["ward"].queryset = Ward.objects.filter(hospital=hospital, is_active=True)

    def clean(self):
        data = super().clean()
        ward, name = data.get("ward"), (data.get("name") or "").strip()
        if ward and name and Room.objects.filter(ward=ward, name__iexact=name).exists():
            raise forms.ValidationError(f"{ward} already has a room called {name}.")
        data["name"] = name
        return data


class BedsForm(forms.Form):
    """Adds one or more beds to a room: "1, 2, 3" adds three."""

    room = forms.ModelChoiceField(queryset=Room.objects.none())
    labels = forms.CharField(max_length=500, help_text="One bed, or several separated by commas (e.g. B1, B2, B3).")

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["room"].queryset = Room.objects.select_related("ward").filter(hospital=hospital, ward__is_active=True)

    def clean(self):
        data = super().clean()
        room, raw = data.get("room"), data.get("labels")
        if not (room and raw):
            return data
        labels = [label.strip() for label in raw.split(",") if label.strip()]
        if not labels:
            raise forms.ValidationError("Enter at least one bed label.")
        if any(len(label) > 20 for label in labels):
            raise forms.ValidationError("A bed label is at most 20 characters.")
        if len({label.lower() for label in labels}) != len(labels):
            raise forms.ValidationError("A label is repeated.")
        taken = [b.label for b in Bed.objects.filter(room=room) if b.label.lower() in {label.lower() for label in labels}]
        if taken:
            raise forms.ValidationError(f"{room} already has bed(s): {', '.join(taken)}.")
        data["labels"] = labels
        return data


class BedStatusForm(forms.Form):
    status = forms.ChoiceField(choices=Bed.Status.choices)


def free_beds(hospital):
    """Beds a patient can be put in now: active ward, marked available, no open admission."""
    return Bed.objects.select_related("room__ward").filter(
        hospital=hospital, room__ward__is_active=True, status=Bed.Status.AVAILABLE,
    # Not `.exclude(admissions__discharged_at__isnull=True)`: its LEFT JOIN also excludes never-used beds.
    ).exclude(pk__in=Admission.objects.filter(discharged_at__isnull=True).values("bed"))


def _doctor_choices(field, hospital):
    """The hospital's active doctors, by name, so a forged id is "not a valid choice"."""
    field.queryset = Membership.objects.select_related("user").filter(
        hospital=hospital, role=Membership.Role.DOCTOR, is_active=True,
    ).order_by("user__username")
    field.label_from_instance = lambda m: m.user.get_full_name() or m.user.get_username()


class AdmissionForm(forms.ModelForm):
    class Meta:
        model = Admission
        fields = ["bed", "doctor", "reason"]

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bed"].queryset = free_beds(hospital)
        _doctor_choices(self.fields["doctor"], hospital)


class AttendingForm(forms.ModelForm):
    class Meta:
        model = Admission
        fields = ["doctor"]
        labels = {"doctor": "New attending doctor"}

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        _doctor_choices(self.fields["doctor"], hospital)


class TransferForm(forms.Form):
    to_bed = forms.ModelChoiceField(queryset=Bed.objects.none(), label="Move to bed")

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["to_bed"].queryset = free_beds(hospital)


class NursingEntryForm(forms.ModelForm):
    class Meta:
        model = NursingEntry
        fields = [*NursingEntry.VITAL_FIELDS, "on_oxygen", "consciousness", "note"]
        widgets = {
            "note": forms.Textarea(attrs={"rows": 3}),
            "on_oxygen": forms.Select(choices=[("unknown", "—"), ("false", "No (room air)"), ("true", "Yes")]),
        }

    def clean(self):
        data = super().clean()
        if not self.errors and all(data.get(f) in (None, "") for f in self.Meta.fields):
            raise forms.ValidationError("Record at least one vital sign or a note.")
        return data


class MedicationOrderForm(forms.ModelForm):
    class Meta:
        model = MedicationOrder
        fields = ["medicine", "dose", "frequency", "instructions"]

    def __init__(self, *args, hospital, covering=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["medicine"].queryset = Medicine.objects.filter(hospital=hospital, is_active=True)
        if covering:  # not the attending doctor, as for discharge
            self.fields["covering"] = forms.BooleanField(
                label="I am covering for the attending doctor and order this on their behalf",
                error_messages={"required": "The attending doctor writes the orders; tick the box if you are covering for them."},
            )


class AdministrationForm(forms.ModelForm):
    class Meta:
        model = MedicationAdministration
        fields = ["status", "note"]

    def clean(self):
        data = super().clean()
        if data.get("status") in ("held", "refused") and not data.get("note", "").strip():
            raise forms.ValidationError("Say why the dose was held or refused.")
        return data


class DischargeForm(forms.ModelForm):
    class Meta:
        model = Admission
        fields = ["outcome", "final_diagnosis", "hospital_course", "discharge_medications", "follow_up"]

    def __init__(self, *args, covering=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["outcome"].required = True
        self.fields["final_diagnosis"].required = True
        if covering:  # not the attending doctor: say so, on the record
            self.fields["covering"] = forms.BooleanField(
                label="I am covering for the attending doctor and discharge this patient on their behalf",
                error_messages={"required": "Only the attending doctor discharges; tick the box if you are covering for them."},
            )
