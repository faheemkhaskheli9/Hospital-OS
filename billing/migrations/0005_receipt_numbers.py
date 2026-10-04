"""Per-hospital receipt numbers. Existing payments are numbered 1, 2, ... per hospital in the order received."""

from django.db import migrations, models


def backfill(apps, schema_editor):
    Payment = apps.get_model("billing", "Payment")
    counters = {}
    for pk, hospital_id in Payment.objects.order_by("received_at", "pk").values_list("pk", "hospital_id"):
        counters[hospital_id] = counters.get(hospital_id, 0) + 1
        Payment.objects.filter(pk=pk).update(number=counters[hospital_id])


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0004_service_catalogue'),
    ]

    operations = [
        migrations.AddField(
            model_name='payment',
            name='number',
            field=models.PositiveIntegerField(null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
