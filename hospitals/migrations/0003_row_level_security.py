"""PostgreSQL row-level security: the second tenant-isolation layer.

Every table with a hospital_id column (except Membership, which the middleware reads
across hospitals to pick one) only shows and accepts rows for the hospital in the
`app.hospital_id` session setting. CurrentHospitalMiddleware sets it per request. Unset
or empty means no restriction: migrations, management commands, and requests with no
hospital bound. No-op on SQLite.
"""

from django.db import migrations

# A new tenant model's table goes in a new migration's TENANT_TABLES that calls `policies()` (hospitals.tests checks).
TENANT_TABLES = [
    "hospitals_auditevent",
    "patients_patient",
    "opd_department", "opd_doctorschedule", "opd_visit", "opd_consultation", "opd_prescription",
    "ipd_ward", "ipd_room", "ipd_bed", "ipd_admission", "ipd_transfer", "ipd_nursingentry",
    "lab_labtest", "lab_laborder",
    "pharmacy_medicine", "pharmacy_batch", "pharmacy_stockmovement",
    "billing_charge", "billing_invoice", "billing_payment",
]

SETTING = "NULLIF(current_setting('app.hospital_id', true), '')"


def policies(tables):
    """The RunPython operation that adds the policy to `tables`; later migrations reuse it for new tables."""

    def enable(apps, schema_editor):
        if schema_editor.connection.vendor != "postgresql":
            return
        for table in tables:
            schema_editor.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            # FORCE: also applies to the table owner, which is usually the app's own role.
            schema_editor.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            schema_editor.execute(
                f"CREATE POLICY tenant_isolation ON {table} "
                f"USING ({SETTING} IS NULL OR hospital_id = {SETTING}::bigint)"
            )

    def disable(apps, schema_editor):
        if schema_editor.connection.vendor != "postgresql":
            return
        for table in tables:
            schema_editor.execute(f"DROP POLICY tenant_isolation ON {table}")
            schema_editor.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
            schema_editor.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    return migrations.RunPython(enable, disable)


class Migration(migrations.Migration):

    dependencies = [
        ('hospitals', '0002_hospital_currency'),
        ('patients', '0001_initial'),
        ('opd', '0005_consultation_fee'),
        ('ipd', '0004_bed_day_rate'),
        ('lab', '0003_lab_test_price'),
        ('pharmacy', '0003_medicine_unit_price'),
        ('billing', '0002_invoices_payments'),
    ]

    operations = [policies(TENANT_TABLES)]
