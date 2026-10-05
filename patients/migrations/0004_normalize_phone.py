"""Store every patient phone in one form ("0300-1234567", "+92 300 1234567" -> "03001234567") so duplicates match."""

from django.db import migrations

from patients.models import normalize_phone


def normalize(apps, schema_editor):
    Patient = apps.get_model("patients", "Patient")
    for pk, phone in Patient.objects.exclude(phone="").values_list("pk", "phone"):
        if normalize_phone(phone) != phone:
            Patient.objects.filter(pk=pk).update(phone=normalize_phone(phone))


class Migration(migrations.Migration):

    dependencies = [
        ('patients', '0003_allergy_status_nkda'),
    ]

    operations = [
        migrations.RunPython(normalize, migrations.RunPython.noop),
    ]
