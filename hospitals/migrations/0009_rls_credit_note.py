"""Row-level security for billing credit notes (see 0003)."""

from importlib import import_module

from django.db import migrations

rls = import_module("hospitals.migrations.0003_row_level_security")

TENANT_TABLES = ["billing_creditnote"]


class Migration(migrations.Migration):

    dependencies = [
        ('hospitals', '0008_hospital_allergy_recheck_months'),
        ('billing', '0007_credit_notes'),
    ]

    operations = [rls.policies(TENANT_TABLES)]
