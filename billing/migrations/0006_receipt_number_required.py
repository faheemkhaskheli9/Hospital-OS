"""Receipt numbers required and unique per hospital (a separate migration so PostgreSQL alters the table
outside the backfill's transaction)."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0005_receipt_numbers'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payment',
            name='number',
            field=models.PositiveIntegerField(),
        ),
        migrations.AddConstraint(
            model_name='payment',
            constraint=models.UniqueConstraint(fields=('hospital', 'number'), name='receipt_number_unique_per_hospital'),
        ),
    ]
