import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.products.models import Product, ProductVariant
from apps.shops.models import Shop
from apps.staff.models import StaffProfile

from .models import Purchase, PurchaseItem, Supplier

User = get_user_model()


class PurchaseSyncTests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop A")
        self.other_shop = Shop.objects.create(name="Shop B")
        user = User.objects.create_user(
            username="owner@example.test",
            email="owner@example.test",
            password="A-Strong-Passphrase-8391",
            role=User.Role.OWNER,
            shop=self.shop,
        )
        self.client.force_authenticate(user)
        self.variant = self._variant(self.shop)
        self.other_variant = self._variant(self.other_shop)
        self.supplier_id = uuid.uuid4()
        self.purchase_id = uuid.uuid4()
        self.item_id = uuid.uuid4()
        self.timestamp = "2026-09-30T12:00:00Z"
        self.payload = {
            "suppliers": [{
                "id": str(self.supplier_id),
                "name": "Local Wholesale",
                "is_active": True,
                "created_at": self.timestamp,
                "updated_at": self.timestamp,
            }],
            "purchases": [{
                "id": str(self.purchase_id),
                "supplier_id": str(self.supplier_id),
                "status": "received",
                "invoice_reference": "INV-001",
                "total_cents": 75000,
                "created_at": self.timestamp,
                "updated_at": self.timestamp,
            }],
            "items": [{
                "id": str(self.item_id),
                "purchase_id": str(self.purchase_id),
                "product_variant_id": str(self.variant.client_id),
                "quantity_milli_units": 1000,
                "purchase_price_cents": 75000,
                "subtotal_cents": 75000,
                "created_at": self.timestamp,
                "updated_at": self.timestamp,
            }],
        }

    @staticmethod
    def _variant(shop):
        product = Product.objects.create(shop=shop, name="Gin")
        return ProductVariant.objects.create(
            shop=shop,
            product=product,
            client_id=uuid.uuid4(),
        )

    def test_sync_preserves_supplier_purchase_and_lines(self):
        result = self.client.post("/api/purchases/sync/", self.payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertTrue(Supplier.objects.filter(shop=self.shop, client_id=self.supplier_id).exists())
        purchase = Purchase.objects.get(shop=self.shop, client_id=self.purchase_id)
        item = PurchaseItem.objects.get(shop=self.shop, client_id=self.item_id)
        self.assertEqual(purchase.supplier.client_id, self.supplier_id)
        self.assertEqual(item.product_variant, self.variant)

    def test_retry_is_idempotent(self):
        first = self.client.post("/api/purchases/sync/", self.payload, format="json")
        second = self.client.post("/api/purchases/sync/", self.payload, format="json")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(Purchase.objects.filter(shop=self.shop).count(), 1)
        self.assertEqual(PurchaseItem.objects.filter(shop=self.shop).count(), 1)

    def test_other_shop_variant_is_rejected(self):
        payload = {**self.payload, "items": [
            {**self.payload["items"][0], "product_variant_id": str(self.other_variant.client_id)}
        ]}

        result = self.client.post("/api/purchases/sync/", payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Purchase.objects.filter(shop=self.shop).exists())

    def test_other_shop_data_is_not_downloaded(self):
        Supplier.objects.create(
            shop=self.other_shop,
            client_id=uuid.uuid4(),
            name="Other supplier",
            created_at="2026-09-30T12:00:00Z",
            updated_at="2026-09-30T12:00:00Z",
        )

        result = self.client.get("/api/purchases/sync/")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["suppliers"], [])

    def test_staff_reference_must_belong_to_same_shop(self):
        staff = StaffProfile.objects.create(
            shop=self.other_shop,
            client_id=uuid.uuid4(),
            name="Other staff",
            role=StaffProfile.Role.CASHIER,
            created_at="2026-09-30T12:00:00Z",
            updated_at="2026-09-30T12:00:00Z",
        )
        payload = {**self.payload, "purchases": [
            {**self.payload["purchases"][0], "staff_id": str(staff.client_id)}
        ]}

        result = self.client.post("/api/purchases/sync/", payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Purchase.objects.filter(shop=self.shop).exists())