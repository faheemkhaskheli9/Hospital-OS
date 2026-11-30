from django import forms
from django.contrib.auth import get_user_model

from .models import Hospital, Membership


class HospitalSettingsForm(forms.ModelForm):
    """Settings the hospital admin owns. Currency is only a label on amounts, so it locks once
    anything has been charged: changing it then would relabel every earlier bill and invoice."""

    currency = forms.RegexField(regex=r"^[A-Za-z]{3}$", error_messages={"invalid": "Use a 3-letter ISO code, e.g. PKR."})
    allergy_recheck_months = forms.IntegerField(
        min_value=0, max_value=120, label="Re-ask allergies after (months)",
        help_text='Outpatients are asked again when "no known allergies" is older than this; 0 = never.')
    discount_cap_percent = forms.IntegerField(
        min_value=0, max_value=100, label="Discount cap (% of the account)",
        help_text="Billing officers may discount up to this share of an account's charges; above it only the admin. 100 = no cap.")

    till_float = forms.DecimalField(min_value=0, max_digits=12, decimal_places=2, label="Opening float per till",
                                    help_text="Change money each cashier's drawer starts a shift with.")
    till_signoff_above = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=2, label="Till differences needing sign-off above",
        help_text="A till close off by more than this needs a billing officer or admin other than the cashier to confirm it; 0 = any difference.")

    class Meta:
        model = Hospital
        fields = ["currency", "allergy_recheck_months", "discount_cap_percent", "till_float", "till_signoff_above"]

    def __init__(self, *args, currency_locked=False, **kwargs):
        super().__init__(*args, **kwargs)
        if currency_locked:
            self.fields["currency"].disabled = True
            self.fields["currency"].help_text = "Locked: charges have been posted in this currency."

    def clean_currency(self):
        return self.cleaned_data["currency"].upper()


class StaffAddForm(forms.Form):
    username = forms.CharField(max_length=150, validators=[get_user_model().username_validator])
    role = forms.ChoiceField(choices=Membership.Role.choices)


class StaffUpdateForm(forms.ModelForm):
    class Meta:
        model = Membership
        fields = ["role", "is_active"]
