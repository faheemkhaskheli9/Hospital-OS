from django import forms
from django.utils import timezone

from .models import Batch, Medicine


class MedicineForm(forms.ModelForm):
    class Meta:
        model = Medicine
        fields = ["name", "strength", "form", "reorder_level"]

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.hospital = hospital

    def clean(self):
        data = super().clean()
        data["name"], data["strength"] = data.get("name", "").strip(), data.get("strength", "").strip()
        if Medicine.objects.filter(hospital=self.hospital, name__iexact=data["name"], strength__iexact=data["strength"],
                                   form=data.get("form")).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This medicine (same name, strength and form) is already in the catalogue.")
        return data


class ReceiveForm(forms.Form):
    batch_no = forms.CharField(label="Batch no.", max_length=40)
    expiry = forms.DateField(help_text="Last usable day (YYYY-MM-DD).")
    quantity = forms.IntegerField(min_value=1, help_text="Units received.")
    reason = forms.CharField(label="Supplier / invoice", max_length=200, required=False)

    def __init__(self, *args, medicine, **kwargs):
        super().__init__(*args, **kwargs)
        self.medicine = medicine

    def clean_batch_no(self):
        return self.cleaned_data["batch_no"].strip().upper()

    def clean_expiry(self):
        expiry = self.cleaned_data["expiry"]
        if expiry < timezone.localdate():
            raise forms.ValidationError("This batch has already expired; do not receive it.")
        return expiry

    def clean(self):
        data = super().clean()
        existing = Batch.objects.filter(medicine=self.medicine, batch_no=data.get("batch_no")).first()
        if existing and data.get("expiry") and existing.expiry != data["expiry"]:
            self.add_error("expiry", f"Batch {existing.batch_no} is already recorded with expiry {existing.expiry:%Y-%m-%d}.")
        return data


class DispenseForm(forms.Form):
    item = forms.ModelChoiceField(queryset=None, widget=forms.HiddenInput)
    medicine = forms.ModelChoiceField(queryset=None, help_text="Catalogue item matching the prescribed medicine.")
    quantity = forms.IntegerField(min_value=1, help_text="Units to hand over.")

    def __init__(self, *args, prescription, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["item"].queryset = prescription.items.all()
        self.fields["medicine"].queryset = Medicine.objects.filter(hospital=prescription.hospital, is_active=True)


class WardDispenseForm(forms.Form):
    order = forms.ModelChoiceField(queryset=None, widget=forms.HiddenInput)
    quantity = forms.IntegerField(min_value=1, help_text="Units to issue to the ward.")

    def __init__(self, *args, admission, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["order"].queryset = admission.medication_orders.select_related("medicine")


class AdjustForm(forms.Form):
    quantity = forms.IntegerField(help_text="Negative to remove (damaged, expired, count short); positive to add (count over).")
    reason = forms.CharField(max_length=200)

    def clean_quantity(self):
        if self.cleaned_data["quantity"] == 0:
            raise forms.ValidationError("Enter a non-zero quantity.")
        return self.cleaned_data["quantity"]
