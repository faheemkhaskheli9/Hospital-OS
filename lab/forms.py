from django import forms

from .models import LabOrderItem, LabTest


class LabOrderForm(forms.Form):
    tests = forms.ModelMultipleChoiceField(queryset=LabTest.objects.none(), widget=forms.CheckboxSelectMultiple)
    clinical_note = forms.CharField(max_length=200, required=False, help_text="Relevant history for the lab, e.g. fasting, on warfarin.")

    def __init__(self, *args, hospital, covering=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tests"].queryset = LabTest.objects.filter(hospital=hospital, is_active=True)
        if covering:  # a stay's tests, ordered by a doctor who is not its attending one (as for medication orders)
            self.fields["covering"] = forms.BooleanField(
                label="I am covering for the attending doctor and order these tests on their behalf",
                error_messages={"required": "The attending doctor orders the tests; tick the box if you are covering for them."},
            )


class ResultForm(forms.ModelForm):
    class Meta:
        model = LabOrderItem
        fields = ["result_value", "result_text"]
        labels = {"result_value": "Result (number)", "result_text": "Result (text) / comment"}

    def clean(self):
        data = super().clean()
        if data.get("result_value") is None and not data.get("result_text", "").strip():
            raise forms.ValidationError("Enter a numeric result, a text result, or both.")
        return data


class AmendForm(ResultForm):
    """A corrected result plus the reason. `amendments` is the count the form was based on, so an
    amendment made meanwhile by someone else is never silently overridden."""

    reason = forms.CharField(max_length=200)
    amendments = forms.IntegerField(widget=forms.HiddenInput)

    def clean(self):
        data = super().clean()
        item = self.instance
        if (data.get("result_value"), data.get("result_text", "").strip()) == (item.result_value, item.result_text):
            raise forms.ValidationError("The result is unchanged.")
        return data


class LabTestForm(forms.ModelForm):
    class Meta:
        model = LabTest
        fields = ["code", "name", "sample", "unit", "ref_low", "ref_high", "ref_text", "crit_low", "crit_high"]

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
        crit_low, crit_high = data.get("crit_low"), data.get("crit_high")
        if crit_low is not None and crit_high is not None and crit_low >= crit_high:
            self.add_error("crit_high", "Must be above the critical low.")
        if crit_low is not None and low is not None and crit_low >= low:
            self.add_error("crit_low", "Must be below the reference low.")
        if crit_high is not None and high is not None and crit_high <= high:
            self.add_error("crit_high", "Must be above the reference high.")
        return data
