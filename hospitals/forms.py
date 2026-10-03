from django import forms
from django.contrib.auth import get_user_model

from .models import Membership


class StaffAddForm(forms.Form):
    username = forms.CharField(max_length=150, validators=[get_user_model().username_validator])
    role = forms.ChoiceField(choices=Membership.Role.choices)


class StaffUpdateForm(forms.ModelForm):
    class Meta:
        model = Membership
        fields = ["role", "is_active"]
