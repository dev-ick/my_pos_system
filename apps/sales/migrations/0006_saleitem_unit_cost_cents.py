from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0005_salesreturn_cash_session"),
    ]

    operations = [
        migrations.AddField(
            model_name="saleitem",
            name="unit_cost_cents",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
    ]
