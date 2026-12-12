from datetime import timedelta
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.sales.models import Sale
from apps.shops.models import Shop

from .models import Payment
from .services import expire_stk_payments


@override_settings(MPESA_STK_TIMEOUT_SECONDS=300, MPESA_CALLBACK_TOKEN="test-token")
class StkPaymentExpiryTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Timeout Shop")
        self.sale = Sale.objects.create(
            shop=self.shop,
            client_id=uuid.uuid4(),
            subtotal_cents=25000,
            total_cents=25000,
            status=Sale.Status.PAYMENT_PENDING,
            payment_status=Sale.PaymentStatus.PENDING,
            created_at=timezone.now(),
            updated_at=timezone.now(),
        )
        self.payment = Payment.objects.create(
            shop=self.shop,
            client_id=uuid.uuid4(),
            sale=self.sale,
            amount_cents=25000,
            method=Payment.Method.MPESA,
            status=Payment.Status.PENDING,
            source=Payment.Source.DARAJA_STK,
            phone_number="254700000001",
            checkout_request_id="checkout-timeout",
            stk_expires_at=timezone.now() - timedelta(seconds=1),
            created_at=timezone.now(),
            updated_at=timezone.now(),
        )

    @patch("apps.payments.views.request_stk_push")
    def test_stk_expiry_starts_after_provider_accepts_request(self, stk_push):
        self.payment.status = Payment.Status.FAILED
        self.payment.save(update_fields=["status"])
        stk_push.return_value = {
            "ResponseCode": "0",
            "MerchantRequestID": "merchant-timeout",
            "CheckoutRequestID": "checkout-new",
        }
        user = get_user_model().objects.create_user(
            username="stk-owner@example.test",
            email="stk-owner@example.test",
            password="test-password",
            role="OWNER",
            shop=self.shop,
        )
        client = APIClient()
        client.force_authenticate(user)
        before_request = timezone.now()

        result = client.post(
            "/api/payments/stk/",
            {
                "id": str(uuid.uuid4()),
                "sale_id": str(self.sale.client_id),
                "phone_number": "0700000001",
            },
            format="json",
        )

        self.assertEqual(result.status_code, 202)
        payment = Payment.objects.get(checkout_request_id="checkout-new")
        self.assertGreaterEqual(payment.stk_expires_at, before_request + timedelta(seconds=299))
        self.assertLessEqual(payment.stk_expires_at, timezone.now() + timedelta(seconds=300))

    def test_expiry_fails_payment_and_cancels_sale(self):
        self.assertEqual(expire_stk_payments(), 1)

        self.payment.refresh_from_db()
        self.sale.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.FAILED)
        self.assertIn("timeout", self.payment.callback_payload)
        self.assertEqual(self.sale.status, Sale.Status.CANCELLED)
        self.assertEqual(self.sale.payment_status, Sale.PaymentStatus.FAILED)
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="payment.stk_timeout",
                entity_client_id=self.payment.client_id,
            ).exists()
        )
        self.assertEqual(expire_stk_payments(), 0)

    def test_expiry_uses_updated_at_for_pre_migration_stk_requests(self):
        self.payment.stk_expires_at = None
        self.payment.updated_at = timezone.now() - timedelta(seconds=301)
        self.payment.save(update_fields=["stk_expires_at", "updated_at"])

        self.assertEqual(expire_stk_payments(), 1)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.FAILED)

    def test_late_valid_success_callback_overrides_timeout(self):
        expire_stk_payments()
        callback = APIClient().post(
            "/api/payments/callbacks/stk/?token=test-token",
            {
                "Body": {
                    "stkCallback": {
                        "CheckoutRequestID": self.payment.checkout_request_id,
                        "ResultCode": 0,
                        "CallbackMetadata": {
                            "Item": [
                                {"Name": "Amount", "Value": 250},
                                {"Name": "MpesaReceiptNumber", "Value": "QWE123ABC9"},
                                {"Name": "PhoneNumber", "Value": 254700000001},
                            ],
                        },
                    },
                },
            },
            format="json",
        )

        self.assertEqual(callback.status_code, 200)
        self.payment.refresh_from_db()
        self.sale.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.Status.COMPLETED)
        self.assertEqual(self.payment.provider_receipt_number, "QWE123ABC9")
        self.assertEqual(self.sale.status, Sale.Status.COMPLETED)
        self.assertEqual(self.sale.payment_status, Sale.PaymentStatus.PAID)
