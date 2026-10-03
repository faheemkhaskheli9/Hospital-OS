from django import forms

from .models import Patient


class PatientForm(forms.ModelForm):
    class Meta:
        model = Patient
        fields = ["full_name", "sex", "date_of_birth", "phone", "cnic", "address"]
        widgets = {"date_of_birth": forms.DateInput(attrs={"type": "date"})}
