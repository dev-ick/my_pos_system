from datetime import datetime, timezone
import uuid

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class ReceiptNumberBackfillTests(TransactionTestCase):
    migrate_from = [
        ("sales", "0003_salesreturn_salesreturnitem_and_more"),
        ("shops", "0002_shop_client_id"),
    ]
    migrate_to = [
        ("sales", "0004_sale_receipt_number"),
        ("shops", "0003_shop_next_receipt_sequence"),
    ]

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        Shop = old_apps.get_model("shops", "Shop")
        Sale = old_apps.get_model("sales", "Sale")
        shop = Shop.objects.create(name="Acme & Bottles")
        other_shop = Shop.objects.create(name="Corner Shop")
        late = datetime(2025, 2, 2, 12, tzinfo=timezone.utc)
        early = datetime(2025, 2, 1, 12, tzinfo=timezone.utc)
        Sale.objects.create(
            shop=shop,
            client_id=uuid.uuid4(),
            subtotal_cents=100,
            total_cents=100,
            created_at=late,
            updated_at=late,
        )
        Sale.objects.create(
            shop=shop,
            client_id=uuid.uuid4(),
            subtotal_cents=100,
            total_cents=100,
            created_at=early,
            updated_at=early,
        )
        Sale.objects.create(
            shop=other_shop,
            client_id=uuid.uuid4(),
            subtotal_cents=100,
            total_cents=100,
            created_at=early,
            updated_at=early,
        )

        executor = MigrationExecutor(connection)
        executor.migrate(self.migrate_to)
        self.apps = executor.loader.project_state(self.migrate_to).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDown()

    def test_backfills_in_created_order_and_sets_each_shop_counter(self):
        Sale = self.apps.get_model("sales", "Sale")
        Shop = self.apps.get_model("shops", "Shop")
        shop = Shop.objects.get(name="Acme & Bottles")
        other_shop = Shop.objects.get(name="Corner Shop")
        receipts = list(
            Sale.objects.filter(shop=shop)
            .order_by("created_at")
            .values_list("receipt_number", flat=True)
        )
        other_receipt = Sale.objects.get(shop=other_shop).receipt_number

        self.assertEqual(
            receipts,
            ["AB-20250201-000001", "AB-20250202-000002"],
        )
        self.assertEqual(other_receipt, "CS-20250201-000001")
        self.assertEqual(shop.next_receipt_sequence, 3)
        self.assertEqual(other_shop.next_receipt_sequence, 2)
