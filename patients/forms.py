from django import forms

from .models import Allergy, Patient


class AllergyForm(forms.ModelForm):
    class Meta:
        model = Allergy
        fields = ["substance", "reaction"]

    def clean_substance(self):
        substance = self.cleaned_data["substance"].strip()
        if len(substance) < 3:  # a 1-2 letter substance would match almost every medicine name
            raise forms.ValidationError("Enter at least 3 letters.")
        return substance


class PatientForm(forms.ModelForm):
    class Meta:
        model = Patient
        fields = ["full_name", "sex", "date_of_birth", "phone", "cnic", "address"]
        widgets = {"date_of_birth": forms.DateInput(attrs={"type": "date"})}
