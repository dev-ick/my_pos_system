import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.products.models import Product, ProductVariant
from apps.shops.models import Shop

from .models import Promotion, PromotionVariant

User = get_user_model()


class PromotionSyncTests(APITestCase):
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
        self.promotion_id = uuid.uuid4()
        self.assignment_id = uuid.uuid4()
        self.timestamp = "2026-09-30T12:00:00Z"
        self.payload = {
            "promotions": [{
                "id": str(self.promotion_id),
                "name": "Weekend offer",
                "discount_type": "PERCENT",
                "discount_value": 1000,
                "is_active": True,
                "created_at": self.timestamp,
                "updated_at": self.timestamp,
            }],
            "variants": [{
                "id": str(self.assignment_id),
                "promotion_id": str(self.promotion_id),
                "product_variant_id": str(self.variant.client_id),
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

    def test_sync_saves_promotion_and_variant_assignment(self):
        result = self.client.post("/api/promotions/sync/", self.payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        promotion = Promotion.objects.get(shop=self.shop, client_id=self.promotion_id)
        assignment = PromotionVariant.objects.get(shop=self.shop, client_id=self.assignment_id)
        self.assertEqual(promotion.discount_value, 1000)
        self.assertEqual(assignment.product_variant, self.variant)

    def test_sync_retry_is_idempotent(self):
        first = self.client.post("/api/promotions/sync/", self.payload, format="json")
        second = self.client.post("/api/promotions/sync/", self.payload, format="json")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(Promotion.objects.filter(shop=self.shop).count(), 1)
        self.assertEqual(PromotionVariant.objects.filter(shop=self.shop).count(), 1)

    def test_foreign_shop_variant_is_rejected(self):
        payload = {**self.payload, "variants": [
            {**self.payload["variants"][0], "product_variant_id": str(self.other_variant.client_id)}
        ]}

        result = self.client.post("/api/promotions/sync/", payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Promotion.objects.filter(shop=self.shop).exists())

    def test_download_is_scoped_to_authenticated_shop(self):
        Promotion.objects.create(
            shop=self.other_shop,
            client_id=uuid.uuid4(),
            name="Private offer",
            discount_type=Promotion.DiscountType.FIXED,
            discount_value=100,
            created_at="2026-09-30T12:00:00Z",
            updated_at="2026-09-30T12:00:00Z",
        )

        result = self.client.get("/api/promotions/sync/")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["promotions"], [])