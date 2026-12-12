from datetime import datetime, timezone
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from apps.sales.models import Sale
from apps.shops.models import Shop

from .models import Payment

User = get_user_model()


@override_settings(MPESA_CALLBACK_TOKEN="test-callback-token")
class PaymentsApiTests(APITestCase):
	def setUp(self):
		self.shop = Shop.objects.create(
			name="Shop A",
			mpesa_till_number="600001",
		)
		self.other_shop = Shop.objects.create(
			name="Shop B",
			mpesa_till_number="600002",
		)
		user = User.objects.create_user(
			username="owner@example.test",
			email="owner@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.OWNER,
			shop=self.shop,
		)
		self.client.force_authenticate(user)
		self.event_time = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)
		self.sale = self._sale(self.shop)
		self.other_sale = self._sale(self.other_shop)
		self.payment_id = uuid.uuid4()

	def _sale(self, shop):
		return Sale.objects.create(
			shop=shop,
			client_id=uuid.uuid4(),
			subtotal_cents=25000,
			total_cents=25000,
			status=Sale.Status.DRAFT,
			payment_status=Sale.PaymentStatus.UNPAID,
			created_at=self.event_time,
			updated_at=self.event_time,
		)

	@patch("apps.payments.views.request_stk_push")
	def test_stk_request_uses_server_sale_total_and_returns_pending(self, stk_push):
		stk_push.return_value = {
			"ResponseCode": "0",
			"MerchantRequestID": "merchant-1",
			"CheckoutRequestID": "checkout-1",
		}

		result = self.client.post(
			"/api/payments/stk/",
			{
				"id": str(self.payment_id),
				"sale_id": str(self.sale.client_id),
				"phone_number": "+254700000001",
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_202_ACCEPTED)
		payment = Payment.objects.get(shop=self.shop, client_id=self.payment_id)
		self.assertEqual(payment.amount_cents, self.sale.total_cents)
		self.assertEqual(payment.status, Payment.Status.PENDING)
		self.assertEqual(payment.phone_number, "254700000001")
		self.sale.refresh_from_db()
		self.assertEqual(self.sale.status, Sale.Status.PAYMENT_PENDING)

	@patch("apps.payments.views.request_stk_push")
	def test_stk_callback_confirms_only_matching_receipt_amount_and_phone(self, stk_push):
		stk_push.return_value = {
			"ResponseCode": "0",
			"MerchantRequestID": "merchant-1",
			"CheckoutRequestID": "checkout-1",
		}
		self.client.post(
			"/api/payments/stk/",
			{
				"id": str(self.payment_id),
				"sale_id": str(self.sale.client_id),
				"phone_number": "0700000001",
			},
			format="json",
		)

		callback = self.client.post(
			"/api/payments/callbacks/stk/?token=test-callback-token",
			{
				"Body": {
					"stkCallback": {
						"CheckoutRequestID": "checkout-1",
						"ResultCode": 0,
						"CallbackMetadata": {
							"Item": [
								{"Name": "Amount", "Value": 250},
								{"Name": "MpesaReceiptNumber", "Value": "QRS123"},
								{"Name": "PhoneNumber", "Value": 254700000001},
							]
						},
					}
				}
			},
			format="json",
		)

		self.assertEqual(callback.status_code, status.HTTP_200_OK)
		payment = Payment.objects.get(client_id=self.payment_id)
		self.assertEqual(payment.status, Payment.Status.COMPLETED)
		self.assertEqual(payment.provider_receipt_number, "QRS123")
		self.sale.refresh_from_db()
		self.assertEqual(self.sale.payment_status, Sale.PaymentStatus.PAID)

	def test_foreign_shop_sale_cannot_start_stk(self):
		result = self.client.post(
			"/api/payments/stk/",
			{
				"id": str(self.payment_id),
				"sale_id": str(self.other_sale.client_id),
				"phone_number": "0700000001",
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_404_NOT_FOUND)

	def test_c2b_validation_and_confirmation_use_shop_till_and_sale_reference(self):
		payload = {
			"BusinessShortCode": "600001",
			"BillRefNumber": self.sale.payment_reference,
			"TransAmount": "250.00",
			"TransID": "C2B123",
			"MSISDN": "254700000001",
		}
		validation = self.client.post(
			"/api/payments/callbacks/c2b/validation/?token=test-callback-token",
			payload,
			format="json",
		)
		confirmation = self.client.post(
			"/api/payments/callbacks/c2b/confirmation/?token=test-callback-token",
			payload,
			format="json",
		)

		self.assertEqual(validation.data["ResultCode"], 0)
		self.assertEqual(confirmation.data["ResultCode"], 0)
		payment = Payment.objects.get(provider_receipt_number="C2B123")
		self.assertEqual(payment.sale, self.sale)
		self.assertEqual(payment.source, Payment.Source.DARAJA_C2B)
		self.sale.refresh_from_db()
		self.assertEqual(self.sale.payment_status, Sale.PaymentStatus.PAID)

	def test_callback_without_token_is_rejected(self):
		result = self.client.post(
			"/api/payments/callbacks/c2b/confirmation/",
			{"TransID": "C2B123"},
			format="json",
		)

		self.assertEqual(result.data["ResultCode"], 1)

	def test_payment_sync_cannot_import_payment_for_another_shop_sale(self):
		result = self.client.post(
			"/api/payments/sync/",
			{
				"payments": [
					{
						"id": str(uuid.uuid4()),
						"sale_id": str(self.other_sale.client_id),
						"amount_cents": 25000,
						"method": "CASH",
						"status": "completed",
						"created_at": self.event_time.isoformat(),
						"updated_at": self.event_time.isoformat(),
					}
				]
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(Payment.objects.filter(shop=self.shop).exists())

	def test_local_sync_cannot_overwrite_provider_payment_result(self):
		provider_payment = Payment.objects.create(
			shop=self.shop,
			client_id=self.payment_id,
			sale=self.sale,
			amount_cents=self.sale.total_cents,
			method=Payment.Method.MPESA,
			status=Payment.Status.COMPLETED,
			source=Payment.Source.DARAJA_STK,
			reference="QRS123",
			provider_receipt_number="QRS123",
			created_at=self.event_time,
			updated_at=self.event_time,
		)

		result = self.client.post(
			"/api/payments/sync/",
			{
				"payments": [{
					"id": str(self.payment_id),
					"sale_id": str(self.sale.client_id),
					"amount_cents": self.sale.total_cents,
					"method": "MPESA",
					"reference": None,
					"status": "pending",
					"created_at": self.event_time.isoformat(),
					"updated_at": self.event_time.isoformat(),
				}],
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		provider_payment.refresh_from_db()
		self.assertEqual(provider_payment.status, Payment.Status.COMPLETED)
		self.assertEqual(provider_payment.source, Payment.Source.DARAJA_STK)

	def test_cashier_cannot_soft_delete_a_completed_local_payment(self):
		payment = Payment.objects.create(
			shop=self.shop,
			client_id=self.payment_id,
			sale=self.sale,
			amount_cents=self.sale.total_cents,
			method=Payment.Method.CASH,
			status=Payment.Status.COMPLETED,
			source=Payment.Source.LOCAL,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			******,
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)

		result = self.client.post(
			"/api/payments/sync/",
			{
				"payments": [{
					"id": str(payment.client_id),
					"sale_id": str(self.sale.client_id),
					"amount_cents": payment.amount_cents,
					"method": Payment.Method.CASH,
					"status": Payment.Status.COMPLETED,
					"created_at": self.event_time.isoformat(),
					"updated_at": self.event_time.replace(second=1).isoformat(),
					"deleted_at": self.event_time.replace(second=1).isoformat(),
				}],
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
		payment.refresh_from_db()
		self.assertIsNone(payment.deleted_at)

	def test_cashier_cannot_downgrade_a_completed_local_payment(self):
		payment = Payment.objects.create(
			shop=self.shop,
			client_id=self.payment_id,
			sale=self.sale,
			amount_cents=self.sale.total_cents,
			method=Payment.Method.CASH,
			status=Payment.Status.COMPLETED,
			source=Payment.Source.LOCAL,
			created_at=self.event_time,
			updated_at=self.event_time,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			******,
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)

		result = self.client.post(
			"/api/payments/sync/",
			{
				"payments": [{
					"id": str(payment.client_id),
					"sale_id": str(self.sale.client_id),
					"amount_cents": payment.amount_cents,
					"method": Payment.Method.CASH,
					"status": Payment.Status.FAILED,
					"created_at": self.event_time.isoformat(),
					"updated_at": self.event_time.replace(second=1).isoformat(),
				}],
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
		payment.refresh_from_db()
		self.assertEqual(payment.status, Payment.Status.COMPLETED)

# Create your tests here.
