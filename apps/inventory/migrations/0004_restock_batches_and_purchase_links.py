import uuid

import django.db.models.deletion
from django.db import migrations, models


def assign_individual_legacy_batches(apps, schema_editor):
    restock_request_model = apps.get_model("inventory", "RestockRequest")
    database = schema_editor.connection.alias
    batch = []

    for restock_request in (
        restock_request_model.objects.using(database)
        .only("pk")
        .iterator(chunk_size=500)
    ):
        restock_request.batch_id = uuid.uuid4()
        batch.append(restock_request)
        if len(batch) == 500:
            restock_request_model.objects.using(database).bulk_update(
                batch,
                ["batch_id"],
                batch_size=500,
            )
            batch.clear()

    if batch:
        restock_request_model.objects.using(database).bulk_update(
            batch,
            ["batch_id"],
            batch_size=500,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0003_restockrequest"),
        ("purchases", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="restockrequest",
            name="batch_id",
            field=models.UUIDField(db_index=True, default=uuid.uuid4),
        ),
        migrations.AddField(
            model_name="restockrequest",
            name="order_purchase",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="restock_requests",
                to="purchases.purchase",
            ),
        ),
        migrations.AddField(
            model_name="restockrequest",
            name="order_item",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="restock_requests",
                to="purchases.purchaseitem",
            ),
        ),
        migrations.RunPython(
            assign_individual_legacy_batches,
            migrations.RunPython.noop,
        ),
        migrations.AddConstraint(
            model_name="restockrequest",
            constraint=models.UniqueConstraint(
                fields=("shop", "batch_id", "product_variant"),
                name="unique_restock_variant_per_batch",
            ),
        ),
    ]
