from django.db import migrations, models


def backfill_existing_shop_mottos(apps, schema_editor):
    Shop = apps.get_model("shops", "Shop")
    Shop.objects.filter(motto="").update(motto="Your satisfaction, our focus")


class Migration(migrations.Migration):

    dependencies = [
        ("shops", "0003_shop_next_receipt_sequence"),
    ]

    operations = [
        migrations.AddField(
            model_name="shop",
            name="motto",
            field=models.CharField(blank=True, max_length=160),
        ),
        migrations.RunPython(
            backfill_existing_shop_mottos,
            migrations.RunPython.noop,
        ),
    ]
