from django import forms

from .models import LabTest


class LabTestForm(forms.ModelForm):
    class Meta:
        model = LabTest
        fields = ["code", "name", "sample", "unit", "ref_low", "ref_high", "ref_text"]

    def __init__(self, *args, hospital, **kwargs):
        super().__init__(*args, **kwargs)
        self.hospital = hospital

    def clean_code(self):
        code = self.cleaned_data["code"].strip().upper()
        if LabTest.objects.filter(hospital=self.hospital, code__iexact=code).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This hospital already has a test with that code.")
        return code

    def clean(self):
        data = super().clean()
        low, high = data.get("ref_low"), data.get("ref_high")
        if low is not None and high is not None and low > high:
            self.add_error("ref_high", "Must not be below the reference low.")
        if (low is not None or high is not None) and data.get("ref_text", "").strip():
            self.add_error("ref_text", "Give a numeric range or reference text, not both.")
        return data
