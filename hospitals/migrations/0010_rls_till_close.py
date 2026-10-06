"""Row-level security for cashier till closes (see 0003)."""

from importlib import import_module

from django.db import migrations

rls = import_module("hospitals.migrations.0003_row_level_security")

TENANT_TABLES = ["billing_tillclose"]


class Migration(migrations.Migration):

    dependencies = [
        ('hospitals', '0009_rls_credit_note'),
        ('billing', '0008_till_close'),
    ]

    operations = [rls.policies(TENANT_TABLES)]
