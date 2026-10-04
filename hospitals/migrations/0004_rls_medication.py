"""Row-level security for the inpatient medication tables (see 0003)."""

from importlib import import_module

from django.db import migrations

rls = import_module("hospitals.migrations.0003_row_level_security")

TENANT_TABLES = ["ipd_medicationorder", "ipd_medicationadministration"]


class Migration(migrations.Migration):

    dependencies = [
        ('hospitals', '0003_row_level_security'),
        ('ipd', '0005_medication_administration'),
    ]

    operations = [rls.policies(TENANT_TABLES)]
