import uuid
from datetime import datetime, timezone

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.products.models import Product, ProductVariant
from apps.shops.models import Shop

from .models import SaleItem


class SaleCostSyncTests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Profit shop")
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="profit-owner@example.test",
            email="profit-owner@example.test",
            password="test-password",
            role=user_model.Role.OWNER,
            shop=self.shop,
        )
        self.client.force_authenticate(self.user)
        product = Product.objects.create(shop=self.shop, name="Tea")
        self.variant = ProductVariant.objects.create(
            shop=self.shop,
            product=product,
            client_id=uuid.uuid4(),
        )

    def test_sale_sync_stores_and_returns_unit_cost_snapshot(self):
        sale_id = uuid.uuid4()
        item_id = uuid.uuid4()
        timestamp = datetime(2026, 10, 15, 0, tzinfo=timezone.utc).isoformat()
        response = self.client.post(
            "/api/sales/sync/",
            {
                "sales": [
                    {
                        "id": str(sale_id),
                        "subtotal_cents": 2000,
                        "discount_cents": 0,
                        "total_cents": 2000,
                        "status": "completed",
                        "payment_status": "paid",
                        "created_at": timestamp,
                        "updated_at": timestamp,
                    }
                ],
                "items": [
                    {
                        "id": str(item_id),
                        "sale_id": str(sale_id),
                        "product_variant_id": str(self.variant.client_id),
                        "product_name_snapshot": "Tea",
                        "variant_name_snapshot": "Tea",
                        "quantity_milli_units": 1000,
                        "unit_price_cents": 2000,
                        "unit_cost_cents": 1250,
                        "discount_cents": 0,
                        "subtotal_cents": 2000,
                        "created_at": timestamp,
                        "updated_at": timestamp,
                    }
                ],
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        item = SaleItem.objects.get(shop=self.shop, client_id=item_id)
        self.assertEqual(item.unit_cost_cents, 1250)
        self.assertEqual(response.data["items"][0]["unit_cost_cents"], 1250)
