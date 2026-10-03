from django import forms

from .models import Bed, Room, Ward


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
