import re
import unicodedata

from django.db import migrations, models
from django.db.models import Q


def _prefix(name):
    normalized = unicodedata.normalize("NFKD", name)
    ascii_name = normalized.encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[A-Za-z0-9]+", ascii_name.upper())
    if not words:
        return "SHOP"
    if len(words) > 1:
        return "".join(word[0] for word in words)[:12]
    return words[0][:4]


def backfill_receipt_numbers(apps, schema_editor):
    Sale = apps.get_model("sales", "Sale")
    Shop = apps.get_model("shops", "Shop")
    database = schema_editor.connection.alias

    for shop in Shop.objects.using(database).order_by("pk").iterator():
        sequence = 1
        sales = (
            Sale.objects.using(database)
            .filter(shop_id=shop.pk)
            .order_by("created_at", "pk")
            .iterator()
        )
        for sale in sales:
            date = sale.created_at.strftime("%Y%m%d")
            sale.receipt_number = f"{_prefix(shop.name)}-{date}-{sequence:06d}"
            sale.save(using=database, update_fields=["receipt_number"])
            sequence += 1
        Shop.objects.using(database).filter(pk=shop.pk).update(
            next_receipt_sequence=sequence
        )


class Migration(migrations.Migration):

    dependencies = [
        ("sales", "0003_salesreturn_salesreturnitem_and_more"),
        ("shops", "0003_shop_next_receipt_sequence"),
    ]

    operations = [
        migrations.AddField(
            model_name="sale",
            name="receipt_number",
            field=models.CharField(blank=True, editable=False, max_length=40, null=True),
        ),
        migrations.RunPython(
            backfill_receipt_numbers,
            migrations.RunPython.noop,
        ),
        migrations.AddConstraint(
            model_name="sale",
            constraint=models.UniqueConstraint(
                condition=Q(receipt_number__isnull=False),
                fields=("shop", "receipt_number"),
                name="unique_sale_receipt_per_shop",
            ),
        ),
    ]
