"""Row-level security for patient allergies (see 0003)."""

from importlib import import_module

from django.db import migrations

rls = import_module("hospitals.migrations.0003_row_level_security")

TENANT_TABLES = ["patients_allergy"]


class Migration(migrations.Migration):

    dependencies = [
        ('hospitals', '0006_rls_service'),
        ('patients', '0002_allergy'),
    ]

    operations = [rls.policies(TENANT_TABLES)]
