"""Row-level security for OPD leave/holidays (see 0003)."""

from importlib import import_module

from django.db import migrations

rls = import_module("hospitals.migrations.0003_row_level_security")

TENANT_TABLES = ["opd_doctorleave"]


class Migration(migrations.Migration):

    dependencies = [
        ('hospitals', '0004_rls_medication'),
        ('opd', '0006_doctor_leave'),
    ]

    operations = [rls.policies(TENANT_TABLES)]
