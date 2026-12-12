from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("shops", "0002_shop_client_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="shop",
            name="next_receipt_sequence",
            field=models.PositiveBigIntegerField(default=1),
        ),
    ]
