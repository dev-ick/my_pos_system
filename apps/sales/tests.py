from datetime import datetime, timezone
import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.products.models import Product, ProductVariant
from apps.shops.models import Shop
from apps.staff.models import StaffProfile

from .models import Sale, SaleItem, SalesReturn, SalesReturnItem
from apps.payments.models import Payment

User = get_user_model()


class SalesSyncTests(APITestCase):
	def setUp(self):
		self.shop = Shop.objects.create(name="Shop A")
		self.other_shop = Shop.objects.create(name="Shop B")
		self.user = User.objects.create_user(
			username="owner@example.test",
			email="owner@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.OWNER,
			shop=self.shop,
		)
		self.client.force_authenticate(self.user)
		self.staff = StaffProfile.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Cashier",
			role=StaffProfile.Role.CASHIER,
			created_at=datetime(2026, 9, 30, 12, tzinfo=timezone.utc),
			updated_at=datetime(2026, 9, 30, 12, tzinfo=timezone.utc),
		)
		self.variant = self._variant(self.shop, "Gin")
		self.other_variant = self._variant(self.other_shop, "Vodka")
		self.sale_id = uuid.uuid4()
		self.item_id = uuid.uuid4()
		self.event_time = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)

	@staticmethod
	def _variant(shop, name):
		product = Product.objects.create(shop=shop, name=name)
		return ProductVariant.objects.create(
			shop=shop,
			product=product,
			client_id=uuid.uuid4(),
		)

	def _payload(self, variant=None, staff_id=None):
		variant = variant or self.variant
		staff_id = staff_id or self.staff.client_id
		return {
			"sales": [
				{
					"id": str(self.sale_id),
					"staff_id": str(staff_id),
					"subtotal_cents": 10000,
					"discount_cents": 1000,
					"total_cents": 9000,
					"status": "completed",
					"payment_status": "paid",
					"created_at": self.event_time.isoformat(),
					"updated_at": self.event_time.isoformat(),
				}
			],
			"items": [
				{
					"id": str(self.item_id),
					"sale_id": str(self.sale_id),
					"product_variant_id": str(variant.client_id),
					"product_name_snapshot": "Gin",
					"variant_name_snapshot": "Gin 750 ML",
					"sku_snapshot": "GIN-750",
					"barcode_snapshot": "0123456789012",
					"quantity_milli_units": 1000,
					"unit_price_cents": 10000,
					"unit_cost_cents": 5000,
					"discount_cents": 1000,
					"subtotal_cents": 9000,
					"created_at": self.event_time.isoformat(),
					"updated_at": self.event_time.isoformat(),
				}
			],
		}

	def test_sync_preserves_sale_and_receipt_snapshots(self):
		result = self.client.post("/api/sales/sync/", self._payload(), format="json")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		sale = Sale.objects.get(shop=self.shop, client_id=self.sale_id)
		item = SaleItem.objects.get(shop=self.shop, client_id=self.item_id)
		self.assertEqual(sale.staff, self.staff)
		self.assertEqual(sale.total_cents, 9000)
		self.assertRegex(sale.receipt_number, r"^SA-\d{8}-000001$")
		self.assertEqual(
			result.data["sales"][0]["receipt_number"],
			sale.receipt_number,
		)
		self.assertEqual(item.product_variant, self.variant)
		self.assertEqual(item.product_name_snapshot, "Gin")
		self.assertEqual(item.unit_cost_cents, 5000)
		self.assertEqual(result.data["items"][0]["id"], str(self.item_id))

	def test_sale_sync_is_idempotent(self):
		first = self.client.post("/api/sales/sync/", self._payload(), format="json")
		second = self.client.post("/api/sales/sync/", self._payload(), format="json")

		self.assertEqual(first.status_code, status.HTTP_200_OK)
		self.assertEqual(second.status_code, status.HTTP_200_OK)
		self.assertEqual(Sale.objects.filter(shop=self.shop).count(), 1)
		self.assertEqual(SaleItem.objects.filter(shop=self.shop).count(), 1)
		self.assertEqual(
			Sale.objects.get(shop=self.shop).receipt_number[-6:],
			"000001",
		)

	def test_receipt_sequence_increments_per_shop_and_ignores_client_values(self):
		first_payload = self._payload()
		first_payload["sales"][0]["receipt_number"] = "CLIENT-CHOSEN"
		second_sale = {
			**first_payload["sales"][0],
			"id": str(uuid.uuid4()),
		}
		result = self.client.post(
			"/api/sales/sync/",
			{"sales": [first_payload["sales"][0], second_sale], "items": []},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		receipts = sorted(
			Sale.objects.filter(shop=self.shop).values_list(
				"receipt_number",
				flat=True,
			)
		)
		self.assertEqual([receipt[-6:] for receipt in receipts], ["000001", "000002"])
		self.assertTrue(all(receipt.startswith("SA-") for receipt in receipts))

	def test_sale_financial_snapshot_cannot_be_rewritten(self):
		self.client.post("/api/sales/sync/", self._payload(), format="json")
		changed = self._payload()
		changed["sales"][0]["total_cents"] = 9500
		changed["sales"][0]["updated_at"] = (
			self.event_time.replace(second=1).isoformat()
		)

		result = self.client.post("/api/sales/sync/", changed, format="json")

		self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
		sale = Sale.objects.get(shop=self.shop, client_id=self.sale_id)
		self.assertEqual(sale.total_cents, 9000)

	def test_finalized_sale_status_cannot_be_overwritten_by_stale_device(self):
		self.client.post("/api/sales/sync/", self._payload(), format="json")
		changed = self._payload()
		changed["sales"][0]["status"] = "payment_pending"
		changed["sales"][0]["payment_status"] = "pending"
		changed["sales"][0]["updated_at"] = (
			self.event_time.replace(second=1).isoformat()
		)

		result = self.client.post("/api/sales/sync/", changed, format="json")

		self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
		sale = Sale.objects.get(shop=self.shop, client_id=self.sale_id)
		self.assertEqual(sale.status, Sale.Status.COMPLETED)
		self.assertEqual(sale.payment_status, Sale.PaymentStatus.PAID)

	def test_cashier_cannot_soft_delete_a_finalized_sale_through_sync(self):
		self.client.post("/api/sales/sync/", self._payload(), format="json")
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			******,
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		changed = self._payload()
		changed["sales"][0]["deleted_at"] = (
			self.event_time.replace(second=1).isoformat()
		)
		changed["sales"][0]["updated_at"] = (
			self.event_time.replace(second=1).isoformat()
		)

		result = self.client.post("/api/sales/sync/", changed, format="json")

		self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
		sale = Sale.objects.get(shop=self.shop, client_id=self.sale_id)
		self.assertIsNone(sale.deleted_at)

	def test_cashier_cannot_create_a_deleted_finalized_sale(self):
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			******,
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)
		payload = self._payload()
		payload["sales"][0]["deleted_at"] = self.event_time.isoformat()

		result = self.client.post("/api/sales/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
		self.assertFalse(Sale.objects.filter(shop=self.shop).exists())

	def test_foreign_shop_variant_is_rejected(self):
		result = self.client.post(
			"/api/sales/sync/",
			self._payload(variant=self.other_variant),
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(Sale.objects.filter(shop=self.shop).exists())

	def test_foreign_shop_staff_is_rejected(self):
		other_staff = StaffProfile.objects.create(
			shop=self.other_shop,
			client_id=uuid.uuid4(),
			name="Other Cashier",
			role=StaffProfile.Role.CASHIER,
			created_at=self.event_time,
			updated_at=self.event_time,
		)

		result = self.client.post(
			"/api/sales/sync/",
			self._payload(staff_id=other_staff.client_id),
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(Sale.objects.filter(shop=self.shop).exists())

	def test_download_only_returns_authenticated_shop_sales(self):
		Sale.objects.create(
			shop=self.other_shop,
			client_id=uuid.uuid4(),
			subtotal_cents=100,
			total_cents=100,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.event_time,
			updated_at=self.event_time,
		)

		result = self.client.get("/api/sales/sync/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["sales"], [])
		self.assertEqual(result.data["items"], [])


class SalesReturnSyncTests(APITestCase):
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
		self.timestamp = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)
		self.variant = SalesSyncTests._variant(self.shop, "Gin")
		self.sale = Sale.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			subtotal_cents=10000,
			total_cents=10000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		self.cashier_user = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.cashier_profile = StaffProfile.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			user=self.cashier_user,
			name="Cashier",
			email=self.cashier_user.email,
			role=StaffProfile.Role.CASHIER,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		self.sale_item = SaleItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=self.sale,
			product_variant=self.variant,
			product_name_snapshot="Gin",
			variant_name_snapshot="Gin 750 ML",
			quantity_milli_units=1000,
			unit_price_cents=10000,
			discount_cents=0,
			subtotal_cents=10000,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		Payment.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=self.sale,
			amount_cents=10000,
			method=Payment.Method.CASH,
			status=Payment.Status.COMPLETED,
			source=Payment.Source.LOCAL,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		self.return_id = uuid.uuid4()
		self.item_id = uuid.uuid4()
		self.payload = {
			"returns": [{
				"id": str(self.return_id),
				"sale_id": str(self.sale.client_id),
				"refund_amount_cents": 5000,
				"refund_method": "CASH",
				"created_at": self.timestamp.isoformat(),
				"updated_at": self.timestamp.isoformat(),
			}],
			"items": [{
				"id": str(self.item_id),
				"return_id": str(self.return_id),
				"sale_item_id": str(self.sale_item.client_id),
				"product_variant_id": str(self.variant.client_id),
				"quantity_milli_units": 500,
				"refund_amount_cents": 5000,
				"restocked": True,
				"created_at": self.timestamp.isoformat(),
				"updated_at": self.timestamp.isoformat(),
			}],
		}

	def test_return_sync_preserves_header_and_line(self):
		result = self.client.post(
			"/api/sales/returns/sync/",
			self.payload,
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		return_record = SalesReturn.objects.get(shop=self.shop, client_id=self.return_id)
		return_item = SalesReturnItem.objects.get(shop=self.shop, client_id=self.item_id)
		self.assertEqual(return_record.sale, self.sale)
		self.assertEqual(return_item.sale_item, self.sale_item)
		self.assertTrue(return_item.restocked)

	def test_cashier_can_sync_own_return(self):
		self.client.force_authenticate(self.cashier_user)
		payload = {
			**self.payload,
			"returns": [{
				**self.payload["returns"][0],
				"staff_id": str(self.cashier_profile.client_id),
			}],
		}

		result = self.client.post("/api/sales/returns/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			SalesReturn.objects.get(shop=self.shop, client_id=self.return_id).staff,
			self.cashier_profile,
		)

	def test_cashier_cannot_sync_return_attributed_to_another_staff_member(self):
		other_profile = StaffProfile.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Other cashier",
			role=StaffProfile.Role.CASHIER,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		self.client.force_authenticate(self.cashier_user)
		payload = {
			**self.payload,
			"returns": [{
				**self.payload["returns"][0],
				"staff_id": str(other_profile.client_id),
			}],
		}

		result = self.client.post("/api/sales/returns/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_403_FORBIDDEN)
		self.assertFalse(SalesReturn.objects.filter(shop=self.shop).exists())

	def test_full_return_sync_finalizes_sale_on_server(self):
		payload = {
			"returns": [{
				**self.payload["returns"][0],
				"refund_amount_cents": 10000,
			}],
			"items": [{
				**self.payload["items"][0],
				"quantity_milli_units": 1000,
				"refund_amount_cents": 10000,
			}],
		}

		result = self.client.post(
			"/api/sales/returns/sync/",
			payload,
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.sale.refresh_from_db()
		self.assertEqual(self.sale.status, Sale.Status.REFUNDED)
		self.assertEqual(self.sale.payment_status, Sale.PaymentStatus.REFUNDED)

	def test_return_retry_is_idempotent(self):
		first = self.client.post("/api/sales/returns/sync/", self.payload, format="json")
		second = self.client.post("/api/sales/returns/sync/", self.payload, format="json")

		self.assertEqual(first.status_code, status.HTTP_200_OK)
		self.assertEqual(second.status_code, status.HTTP_200_OK)
		self.assertEqual(SalesReturn.objects.filter(shop=self.shop).count(), 1)
		self.assertEqual(SalesReturnItem.objects.filter(shop=self.shop).count(), 1)

	def test_second_return_cannot_exceed_remaining_sold_quantity(self):
		first = self.client.post("/api/sales/returns/sync/", self.payload, format="json")
		second_payload = {
			"returns": [{
				**self.payload["returns"][0],
				"id": str(uuid.uuid4()),
				"refund_amount_cents": 5000,
			}],
			"items": [{
				**self.payload["items"][0],
				"id": str(uuid.uuid4()),
				"return_id": str(uuid.uuid4()),
				"quantity_milli_units": 600,
				"refund_amount_cents": 5000,
			}],
		}
		second_payload["items"][0]["return_id"] = second_payload["returns"][0]["id"]

		second = self.client.post(
			"/api/sales/returns/sync/",
			second_payload,
			format="json",
		)

		self.assertEqual(first.status_code, status.HTTP_200_OK)
		self.assertEqual(second.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(SalesReturn.objects.filter(shop=self.shop).count(), 1)
		self.assertEqual(SalesReturnItem.objects.filter(shop=self.shop).count(), 1)

	def test_refund_cannot_exceed_amount_paid(self):
		payload = {
			**self.payload,
			"returns": [{**self.payload["returns"][0], "refund_amount_cents": 11000}],
			"items": [{**self.payload["items"][0], "refund_amount_cents": 11000}],
		}

		result = self.client.post("/api/sales/returns/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(SalesReturn.objects.filter(shop=self.shop).exists())

	def test_return_cannot_reference_another_shops_sale(self):
		other_sale = Sale.objects.create(
			shop=self.other_shop,
			client_id=uuid.uuid4(),
			subtotal_cents=10000,
			total_cents=10000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		payload = {
			**self.payload,
			"returns": [{**self.payload["returns"][0], "sale_id": str(other_sale.client_id)}],
		}

		result = self.client.post("/api/sales/returns/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(SalesReturn.objects.filter(shop=self.shop).exists())
