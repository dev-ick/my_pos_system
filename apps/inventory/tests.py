from datetime import datetime, timezone
import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.products.models import Product, ProductVariant
from apps.sales.models import Sale, SaleItem, SalesReturn, SalesReturnItem
from apps.shops.models import Shop
from apps.purchases.models import Purchase, PurchaseItem, Supplier

from .models import RestockRequest, StockMovement, VariantInventory

User = get_user_model()


class InventorySyncTests(APITestCase):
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
		self.variant = self._create_variant(self.shop, "Gin")
		self.other_variant = self._create_variant(self.other_shop, "Vodka")
		self.balance_id = uuid.uuid4()
		self.movement_id = uuid.uuid4()
		self.event_time = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)

	@staticmethod
	def _create_variant(shop, name):
		product = Product.objects.create(shop=shop, name=name)
		return ProductVariant.objects.create(
			shop=shop,
			product=product,
			client_id=uuid.uuid4(),
		)

	def _payload(self, variant=None):
		variant = variant or self.variant
		return {
			"balances": [
				{
					"id": str(self.balance_id),
					"product_variant_id": str(variant.client_id),
					"quantity_milli_units": 750000,
					"reorder_level_milli_units": 100000,
				}
			],
			"movements": [
				{
					"id": str(self.movement_id),
					"product_variant_id": str(variant.client_id),
					"transaction_type": "OPENING_BALANCE",
					"quantity_milli_units": 750000,
					"quantity_before_milli_units": 0,
					"quantity_after_milli_units": 750000,
					"created_at": self.event_time.isoformat(),
					"updated_at": self.event_time.isoformat(),
				}
			],
		}

	def _create_completed_sale_item(self, quantity):
		sale = Sale.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			subtotal_cents=quantity * 100,
			total_cents=quantity * 100,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		sale_item = SaleItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			product_variant=self.variant,
			product_name_snapshot="Gin",
			variant_name_snapshot="Gin 750 ML",
			quantity_milli_units=quantity,
			unit_price_cents=100,
			subtotal_cents=quantity * 100,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		return sale, sale_item

	def test_sync_saves_balance_and_movement_for_authenticated_shop(self):
		result = self.client.post(
			"/api/inventory/sync/",
			self._payload(),
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		balance = VariantInventory.objects.get(shop=self.shop)
		movement = StockMovement.objects.get(shop=self.shop)
		self.assertEqual(balance.product_variant, self.variant)
		self.assertEqual(balance.quantity_milli_units, 750000)
		self.assertEqual(movement.product_variant, self.variant)
		self.assertEqual(movement.created_at, self.event_time)

	def test_movement_replay_is_idempotent(self):
		first = self.client.post("/api/inventory/sync/", self._payload(), format="json")
		second = self.client.post("/api/inventory/sync/", self._payload(), format="json")

		self.assertEqual(first.status_code, status.HTTP_200_OK)
		self.assertEqual(second.status_code, status.HTTP_200_OK)
		self.assertEqual(StockMovement.objects.filter(shop=self.shop).count(), 1)

	def test_other_shops_variant_cannot_be_synced(self):
		result = self.client.post(
			"/api/inventory/sync/",
			self._payload(self.other_variant),
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(VariantInventory.objects.filter(shop=self.shop).exists())
		self.assertFalse(StockMovement.objects.filter(shop=self.shop).exists())

	def test_download_is_limited_to_authenticated_shop(self):
		VariantInventory.objects.create(
			shop=self.other_shop,
			client_id=uuid.uuid4(),
			product_variant=self.other_variant,
			quantity_milli_units=500000,
			reorder_level_milli_units=100000,
		)

		result = self.client.get("/api/inventory/sync/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["balances"], [])
		self.assertEqual(result.data["movements"], [])

	def test_sync_requires_authentication(self):
		self.client.force_authenticate(user=None)

		result = self.client.get("/api/inventory/sync/")

		self.assertEqual(result.status_code, status.HTTP_401_UNAUTHORIZED)

	def test_cashier_inventory_sync_only_applies_sales_and_returns(self):
		VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=100,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		sale, sale_item = self._create_completed_sale_item(400)
		payload = {
			"balances": [
				{
					"id": str(self.balance_id),
					"product_variant_id": str(self.variant.client_id),
					"quantity_milli_units": 600,
					"reorder_level_milli_units": 100,
				}
			],
			"movements": [
				{
					"id": str(self.movement_id),
					"product_variant_id": str(self.variant.client_id),
					"sale_id": str(sale.client_id),
					"sale_item_id": str(sale_item.client_id),
					"transaction_type": "SALE",
					"quantity_milli_units": 400,
					"quantity_before_milli_units": 1000,
					"quantity_after_milli_units": 600,
					"created_at": self.event_time.isoformat(),
					"updated_at": self.event_time.isoformat(),
				}
			],
		}

		result = self.client.post(
			"/api/inventory/sync/",
			payload,
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		balance = VariantInventory.objects.get(shop=self.shop)
		self.assertEqual(balance.quantity_milli_units, 600)
		self.assertEqual(StockMovement.objects.get(shop=self.shop).transaction_type, "SALE")

	def test_measured_pour_sale_deducts_fractional_packaged_stock(self):
		self.variant.size_milli_units = 750000
		self.variant.size_unit = "ML"
		self.variant.save(update_fields=["size_milli_units", "size_unit"])
		pour_product = Product.objects.create(shop=self.shop, name="Gin shot")
		pour_variant = ProductVariant.objects.create(
			shop=self.shop,
			product=pour_product,
			size_milli_units=30000,
			size_unit="ML",
			attributes_json={
				"sales_type": "MEASURED_POUR",
				"serving_volume_milli_units": 30000,
				"stock_source_variant_id": str(self.variant.client_id),
			},
		)
		VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=0,
		)
		cashier = User.objects.create_user(
			username="pour-cashier@example.test",
			email="pour-cashier@example.test",
			password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		sale, sale_item = self._create_completed_sale_item(1000)
		sale_item.product_variant = pour_variant
		sale_item.save(update_fields=["product_variant"])
		payload = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 960,
				"reorder_level_milli_units": 0,
			}],
			"movements": [{
				"id": str(self.movement_id),
				"product_variant_id": str(self.variant.client_id),
				"sale_id": str(sale.client_id),
				"sale_item_id": str(sale_item.client_id),
				"transaction_type": "SALE",
				"quantity_milli_units": 40,
				"quantity_before_milli_units": 1000,
				"quantity_after_milli_units": 960,
				"created_at": self.event_time.isoformat(),
				"updated_at": self.event_time.isoformat(),
			}],
		}

		result = self.client.post("/api/inventory/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_200_OK, result.data)
		self.assertEqual(
			VariantInventory.objects.get(shop=self.shop).quantity_milli_units,
			960,
		)

	def test_measured_pour_sync_rejects_excess_stock_deduction(self):
		self.variant.size_milli_units = 750000
		self.variant.size_unit = "ML"
		self.variant.save(update_fields=["size_milli_units", "size_unit"])
		pour_product = Product.objects.create(shop=self.shop, name="Gin shot")
		pour_variant = ProductVariant.objects.create(
			shop=self.shop,
			product=pour_product,
			attributes_json={
				"sales_type": "MEASURED_POUR",
				"serving_volume_milli_units": 30000,
				"stock_source_variant_id": str(self.variant.client_id),
			},
		)
		VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=0,
		)
		cashier = User.objects.create_user(
			username="pour-cashier@example.test",
			email="pour-cashier@example.test",
			password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		sale, sale_item = self._create_completed_sale_item(1000)
		sale_item.product_variant = pour_variant
		sale_item.save(update_fields=["product_variant"])
		payload = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 959,
				"reorder_level_milli_units": 0,
			}],
			"movements": [{
				"id": str(self.movement_id),
				"product_variant_id": str(self.variant.client_id),
				"sale_id": str(sale.client_id),
				"sale_item_id": str(sale_item.client_id),
				"transaction_type": "SALE",
				"quantity_milli_units": 41,
				"quantity_before_milli_units": 1000,
				"quantity_after_milli_units": 959,
				"created_at": self.event_time.isoformat(),
				"updated_at": self.event_time.isoformat(),
			}],
		}

		result = self.client.post("/api/inventory/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(
			VariantInventory.objects.get(shop=self.shop).quantity_milli_units,
			1000,
		)

	def test_cashier_movement_retry_does_not_apply_stock_delta_twice(self):
		VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=100,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		sale, sale_item = self._create_completed_sale_item(400)
		payload = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 600,
				"reorder_level_milli_units": 100,
			}],
			"movements": [{
				"id": str(self.movement_id),
				"product_variant_id": str(self.variant.client_id),
				"sale_id": str(sale.client_id),
				"sale_item_id": str(sale_item.client_id),
				"transaction_type": "SALE",
				"quantity_milli_units": 400,
				"quantity_before_milli_units": 1000,
				"quantity_after_milli_units": 600,
				"created_at": self.event_time.isoformat(),
				"updated_at": self.event_time.isoformat(),
			}],
		}

		first = self.client.post("/api/inventory/sync/", payload, format="json")
		retry = self.client.post("/api/inventory/sync/", payload, format="json")

		self.assertEqual(first.status_code, status.HTTP_200_OK)
		self.assertEqual(retry.status_code, status.HTTP_200_OK)
		self.assertEqual(
			VariantInventory.objects.get(shop=self.shop).quantity_milli_units,
			600,
		)
		self.assertEqual(StockMovement.objects.filter(shop=self.shop).count(), 1)

	def test_cashier_cannot_sync_stock_adjustments(self):
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)

		result = self.client.post(
			"/api/inventory/sync/",
			self._payload(),
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(VariantInventory.objects.filter(shop=self.shop).exists())

	def test_cashier_cannot_apply_unverified_sale_stock(self):
		inventory = VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=100,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
						password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		payload = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 600,
				"reorder_level_milli_units": 100,
			}],
			"movements": [{
				"id": str(self.movement_id),
				"product_variant_id": str(self.variant.client_id),
				"sale_id": str(uuid.uuid4()),
				"sale_item_id": str(uuid.uuid4()),
				"transaction_type": "SALE",
				"quantity_milli_units": 400,
				"quantity_before_milli_units": 1000,
				"quantity_after_milli_units": 600,
				"created_at": self.event_time.isoformat(),
				"updated_at": self.event_time.isoformat(),
			}],
		}

		result = self.client.post("/api/inventory/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		inventory.refresh_from_db()
		self.assertEqual(inventory.quantity_milli_units, 1000)
		self.assertFalse(StockMovement.objects.filter(shop=self.shop).exists())

	def test_cashier_cannot_replay_a_movement_twice_in_one_batch(self):
		inventory = VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=100,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
						password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		sale, sale_item = self._create_completed_sale_item(400)
		movement = {
			"id": str(self.movement_id),
			"product_variant_id": str(self.variant.client_id),
			"sale_id": str(sale.client_id),
			"sale_item_id": str(sale_item.client_id),
			"transaction_type": "SALE",
			"quantity_milli_units": 100,
			"quantity_before_milli_units": 1000,
			"quantity_after_milli_units": 900,
			"created_at": self.event_time.isoformat(),
			"updated_at": self.event_time.isoformat(),
		}
		payload = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 800,
				"reorder_level_milli_units": 100,
			}],
			"movements": [movement, movement],
		}

		result = self.client.post("/api/inventory/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		inventory.refresh_from_db()
		self.assertEqual(inventory.quantity_milli_units, 1000)
		self.assertFalse(StockMovement.objects.filter(shop=self.shop).exists())

	def test_cashier_cannot_apply_unverified_sale_return_stock(self):
		inventory = VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=100,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
						password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		return_id = uuid.uuid4()
		sale_id = uuid.uuid4()
		sale_item_id = uuid.uuid4()
		payload = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 1200,
				"reorder_level_milli_units": 100,
			}],
			"movements": [{
				"id": str(self.movement_id),
				"product_variant_id": str(self.variant.client_id),
				"sale_id": str(sale_id),
				"sale_item_id": str(sale_item_id),
				"transaction_type": "SALE_RETURN",
				"quantity_milli_units": 200,
				"quantity_before_milli_units": 1000,
				"quantity_after_milli_units": 1200,
				"reference": str(return_id),
				"created_at": self.event_time.isoformat(),
				"updated_at": self.event_time.isoformat(),
			}],
		}

		result = self.client.post("/api/inventory/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		inventory.refresh_from_db()
		self.assertEqual(inventory.quantity_milli_units, 1000)
		self.assertFalse(StockMovement.objects.filter(shop=self.shop).exists())

	def test_cashier_sale_return_stock_is_bounded_by_restocked_return_item(self):
		inventory = VariantInventory.objects.create(
			shop=self.shop,
			client_id=self.balance_id,
			product_variant=self.variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=100,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
						password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		sale_id = uuid.uuid4()
		sale_item_id = uuid.uuid4()
		return_id = uuid.uuid4()
		sale = Sale.objects.create(
			shop=self.shop,
			client_id=sale_id,
			subtotal_cents=10000,
			total_cents=10000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		sale_item = SaleItem.objects.create(
			shop=self.shop,
			client_id=sale_item_id,
			sale=sale,
			product_variant=self.variant,
			product_name_snapshot="Gin",
			variant_name_snapshot="Gin 750 ML",
			quantity_milli_units=500,
			unit_price_cents=10000,
			subtotal_cents=10000,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		return_record = SalesReturn.objects.create(
			shop=self.shop,
			client_id=return_id,
			sale=sale,
			refund_amount_cents=4000,
			refund_method=SalesReturn.RefundMethod.CASH,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		SalesReturnItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			return_record=return_record,
			sale_item=sale_item,
			product_variant=self.variant,
			quantity_milli_units=200,
			refund_amount_cents=4000,
			restocked=True,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		payload = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 1200,
				"reorder_level_milli_units": 100,
			}],
			"movements": [{
				"id": str(self.movement_id),
				"product_variant_id": str(self.variant.client_id),
				"sale_id": str(sale_id),
				"sale_item_id": str(sale_item_id),
				"transaction_type": "SALE_RETURN",
				"quantity_milli_units": 200,
				"quantity_before_milli_units": 1000,
				"quantity_after_milli_units": 1200,
				"reference": str(return_id),
				"created_at": self.event_time.isoformat(),
				"updated_at": self.event_time.isoformat(),
			}],
		}

		result = self.client.post("/api/inventory/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		inventory.refresh_from_db()
		self.assertEqual(inventory.quantity_milli_units, 1200)

		over_return = {
			"balances": [{
				"id": str(self.balance_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 1400,
				"reorder_level_milli_units": 100,
			}],
			"movements": [{
				**payload["movements"][0],
				"id": str(uuid.uuid4()),
				"quantity_before_milli_units": 1200,
				"quantity_after_milli_units": 1400,
			}],
		}
		retry = self.client.post(
			"/api/inventory/sync/",
			over_return,
			format="json",
		)

		self.assertEqual(retry.status_code, status.HTTP_400_BAD_REQUEST)
		inventory.refresh_from_db()
		self.assertEqual(inventory.quantity_milli_units, 1200)

class RestockRequestTests(APITestCase):
	def setUp(self):
		self.shop = Shop.objects.create(name="Restock Shop")
		self.other_shop = Shop.objects.create(name="Other Restock Shop")
		self.owner = self._create_user("owner", User.Role.OWNER, self.shop)
		self.cashier = self._create_user("cashier", User.Role.CASHIER, self.shop)
		self.second_cashier = self._create_user(
			"second-cashier",
			User.Role.CASHIER,
			self.shop,
		)
		self.other_owner = self._create_user(
			"other-owner",
			User.Role.OWNER,
			self.other_shop,
		)
		self.other_cashier = self._create_user(
			"other-cashier",
			User.Role.CASHIER,
			self.other_shop,
		)
		self.variant = self._create_variant(self.shop, "Gin")
		self.other_variant = self._create_variant(self.other_shop, "Vodka")
		now = datetime.now(timezone.utc)
		self.supplier = Supplier.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Local Distributor",
			created_at=now,
			updated_at=now,
		)

	@staticmethod
	def _create_user(prefix, role, shop):
		email = f"{prefix}@example.test"
		return User.objects.create_user(
			username=email,
			email=email,
			password="test-password",
			role=role,
			shop=shop,
		)

	@staticmethod
	def _create_variant(shop, name):
		product = Product.objects.create(shop=shop, name=name)
		return ProductVariant.objects.create(
			shop=shop,
			product=product,
			client_id=uuid.uuid4(),
		)

	def _create_request(self, variant=None, shop=None, requester=None):
		shop = shop or self.shop
		variant = variant or self.variant
		requester = requester or self.cashier
		return RestockRequest.objects.create(
			shop=shop,
			product_variant=variant,
			requested_by=requester,
			quantity_milli_units=2500,
			note="Running low",
		)

	def test_cashier_can_submit_and_owner_can_list_pending_requests(self):
		self.client.force_authenticate(self.cashier)
		created = self.client.post(
			"/api/inventory/restock-requests/",
			{
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 2500,
				"note": "  Running low  ",
			},
			format="json",
		)

		self.assertEqual(created.status_code, status.HTTP_201_CREATED)
		self.assertEqual(created.data["requests"][0]["note"], "Running low")
		self.assertEqual(created.data["requests"][0]["product_name"], "Gin")
		self.assertIsNone(created.data["requests"][0]["order_purchase_id"])
		self.assertIsNone(created.data["requests"][0]["order_item_id"])
		self.client.force_authenticate(self.owner)
		listed = self.client.get("/api/inventory/restock-requests/")
		self.assertEqual(listed.status_code, status.HTTP_200_OK)
		self.assertEqual([item["id"] for item in listed.data["requests"]], [
			created.data["requests"][0]["id"],
		])

	def test_cashier_submits_multiple_products_as_one_idempotent_batch(self):
		second_variant = self._create_variant(self.shop, "Whisky")
		batch_id = uuid.uuid4()
		payload = {
			"batch_id": str(batch_id),
			"items": [
				{
					"product_variant_id": str(self.variant.client_id),
					"quantity_milli_units": 2500,
				},
				{
					"product_variant_id": str(second_variant.client_id),
					"quantity_milli_units": 1500,
				},
			],
		}
		self.client.force_authenticate(self.cashier)

		first = self.client.post(
			"/api/inventory/restock-requests/",
			payload,
			format="json",
		)
		retry = self.client.post(
			"/api/inventory/restock-requests/",
			payload,
			format="json",
		)

		self.assertEqual(first.status_code, status.HTTP_201_CREATED)
		self.assertEqual(retry.status_code, status.HTTP_200_OK)
		self.assertEqual(first.data["batch_id"], str(batch_id))
		self.assertEqual(len(first.data["requests"]), 2)
		self.assertEqual(len(retry.data["requests"]), 2)
		self.assertEqual(
			RestockRequest.objects.filter(shop=self.shop, batch_id=batch_id).count(),
			2,
		)

	def test_batch_approval_combines_duplicate_product_requests_once(self):
		first = self._create_request()
		second = self._create_request(requester=self.second_cashier)
		self.client.force_authenticate(self.owner)

		result = self.client.post(
			"/api/inventory/restock-requests/approve/",
			{
				"request_ids": [first.pk],
				"supplier_id": str(self.supplier.client_id),
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(len(result.data["orders"]), 1)
		order_data = result.data["orders"][0]
		self.assertEqual(len(order_data["items"]), 1)
		self.assertEqual(order_data["items"][0]["quantity_milli_units"], 5000)
		first.refresh_from_db()
		second.refresh_from_db()
		self.assertEqual(first.status, RestockRequest.Status.APPROVED)
		self.assertEqual(second.status, RestockRequest.Status.APPROVED)
		self.assertEqual(first.order_item_id, second.order_item_id)
		self.assertEqual(Purchase.objects.filter(shop=self.shop).count(), 1)
		self.assertEqual(PurchaseItem.objects.filter(shop=self.shop).count(), 1)

	def test_later_request_for_ordered_product_reuses_draft_order_line(self):
		first = self._create_request()
		self.client.force_authenticate(self.owner)
		first_result = self.client.post(
			"/api/inventory/restock-requests/approve/",
			{
				"request_ids": [first.pk],
				"supplier_id": str(self.supplier.client_id),
			},
			format="json",
		)
		self.assertEqual(first_result.status_code, status.HTTP_200_OK)

		later = self._create_request(requester=self.second_cashier)
		later_result = self.client.post(
			"/api/inventory/restock-requests/approve/",
			{
				"request_ids": [later.pk],
				"supplier_id": str(self.supplier.client_id),
			},
			format="json",
		)

		self.assertEqual(later_result.status_code, status.HTTP_200_OK)
		first.refresh_from_db()
		later.refresh_from_db()
		self.assertEqual(first.order_purchase_id, later.order_purchase_id)
		self.assertEqual(first.order_item_id, later.order_item_id)
		self.assertEqual(
			Purchase.objects.get(shop=self.shop).items.get().quantity_milli_units,
			5000,
		)
		self.assertEqual(Purchase.objects.filter(shop=self.shop).count(), 1)
		self.assertEqual(PurchaseItem.objects.filter(shop=self.shop).count(), 1)

	def test_batch_approval_creates_one_order_for_multiple_products(self):
		second_variant = self._create_variant(self.shop, "Whisky")
		first = self._create_request()
		second = RestockRequest.objects.create(
			shop=self.shop,
			product_variant=second_variant,
			requested_by=self.cashier,
			batch_id=first.batch_id,
			quantity_milli_units=1250,
		)
		self.client.force_authenticate(self.owner)

		result = self.client.post(
			"/api/inventory/restock-requests/approve/",
			{
				"request_ids": [first.pk, second.pk],
				"supplier_id": str(self.supplier.client_id),
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(len(result.data["orders"]), 1)
		self.assertEqual(len(result.data["orders"][0]["items"]), 2)
		self.assertEqual(Purchase.objects.filter(shop=self.shop).count(), 1)

	def test_declined_product_is_not_included_when_other_request_is_approved(self):
		declined = self._create_request()
		approved_variant = self._create_variant(self.shop, "Whisky")
		approved = RestockRequest.objects.create(
			shop=self.shop,
			product_variant=approved_variant,
			requested_by=self.cashier,
			batch_id=declined.batch_id,
			quantity_milli_units=2500,
		)
		self.client.force_authenticate(self.owner)
		self.client.patch(
			f"/api/inventory/restock-requests/{declined.pk}/",
			{"action": "reject"},
			format="json",
		)

		result = self.client.post(
			"/api/inventory/restock-requests/approve/",
			{
				"request_ids": [approved.pk],
				"supplier_id": str(self.supplier.client_id),
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			[
				item["product_variant_id"]
				for item in result.data["orders"][0]["items"]
			],
			[str(approved_variant.client_id)],
		)
		declined.refresh_from_db()
		self.assertEqual(declined.status, RestockRequest.Status.REJECTED)

	def test_cashier_cannot_list_or_review_and_owner_cannot_submit(self):
		restock_request = self._create_request()
		self.client.force_authenticate(self.cashier)

		self.assertEqual(
			self.client.get("/api/inventory/restock-requests/").status_code,
			status.HTTP_403_FORBIDDEN,
		)
		self.assertEqual(
			self.client.patch(
				f"/api/inventory/restock-requests/{restock_request.pk}/",
				{"action": "approve"},
				format="json",
			).status_code,
			status.HTTP_403_FORBIDDEN,
		)
		self.client.force_authenticate(self.owner)
		self.assertEqual(
			self.client.post(
				"/api/inventory/restock-requests/",
				{
					"product_variant_id": str(self.variant.client_id),
					"quantity_milli_units": 1000,
				},
				format="json",
			).status_code,
			status.HTTP_403_FORBIDDEN,
		)

	def test_approval_authorizes_request_without_changing_stock(self):
		restock_request = self._create_request()
		balance = VariantInventory.objects.create(
			shop=self.shop,
			product_variant=self.variant,
			quantity_milli_units=125000,
			reorder_level_milli_units=50000,
		)
		self.client.force_authenticate(self.owner)

		result = self.client.post(
			"/api/inventory/restock-requests/approve/",
			{
				"request_ids": [restock_request.pk],
				"supplier_id": str(self.supplier.client_id),
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		restock_request.refresh_from_db()
		balance.refresh_from_db()
		self.assertEqual(restock_request.status, RestockRequest.Status.APPROVED)
		self.assertEqual(restock_request.reviewed_by, self.owner)
		self.assertIsNotNone(restock_request.reviewed_at)
		self.assertEqual(balance.quantity_milli_units, 125000)
		self.assertFalse(StockMovement.objects.filter(shop=self.shop).exists())

	def test_owner_cannot_review_another_shops_request(self):
		restock_request = self._create_request(
			variant=self.other_variant,
			shop=self.other_shop,
			requester=self.other_cashier,
		)
		self.client.force_authenticate(self.owner)

		result = self.client.post(
			"/api/inventory/restock-requests/approve/",
			{
				"request_ids": [restock_request.pk],
				"supplier_id": str(self.supplier.client_id),
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_404_NOT_FOUND)
		restock_request.refresh_from_db()
		self.assertEqual(restock_request.status, RestockRequest.Status.PENDING)
