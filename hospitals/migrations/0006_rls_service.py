"""Row-level security for the billing service catalogue (see 0003)."""

from importlib import import_module

from django.db import migrations

rls = import_module("hospitals.migrations.0003_row_level_security")

TENANT_TABLES = ["billing_service"]


class Migration(migrations.Migration):

    dependencies = [
        ('hospitals', '0005_rls_doctor_leave'),
        ('billing', '0004_service_catalogue'),
    ]

    operations = [rls.policies(TENANT_TABLES)]
