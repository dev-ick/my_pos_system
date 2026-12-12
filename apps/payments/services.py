from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import record_event
from apps.sales.models import Sale

from .models import Payment


def expire_stk_payments(*, now=None):
    now = now or timezone.now()
    expired_count = 0
    with transaction.atomic():
        payments = (
            Payment.objects.select_for_update()
            .select_related("shop", "sale")
            .filter(
                source=Payment.Source.DARAJA_STK,
                status=Payment.Status.PENDING,
                deleted_at__isnull=True,
            )
            .filter(
                Q(stk_expires_at__lte=now)
                | Q(
                    stk_expires_at__isnull=True,
                    updated_at__lte=now
                    - timedelta(seconds=settings.MPESA_STK_TIMEOUT_SECONDS),
                )
            )
            .order_by("stk_expires_at")
        )
        for payment in payments:
            payment.status = Payment.Status.FAILED
            payment.updated_at = now
            payload = payment.callback_payload
            if not isinstance(payload, dict):
                payload = {}
            payload["timeout"] = {
                "expired_at": now.isoformat(),
                "timeout_seconds": settings.MPESA_STK_TIMEOUT_SECONDS,
            }
            payment.callback_payload = payload
            payment.save(
                update_fields=["status", "updated_at", "callback_payload"]
            )

            sale = payment.sale
            if sale.status == Sale.Status.PAYMENT_PENDING:
                sale.status = Sale.Status.CANCELLED
                sale.payment_status = Sale.PaymentStatus.FAILED
                sale.updated_at = now
                sale.save(
                    update_fields=["status", "payment_status", "updated_at"]
                )

            record_event(
                shop=payment.shop,
                event_type="payment.stk_timeout",
                entity_type="payment",
                entity_client_id=payment.client_id,
                metadata={
                    "amount_cents": payment.amount_cents,
                    "timeout_seconds": settings.MPESA_STK_TIMEOUT_SECONDS,
                },
            )
            expired_count += 1
    return expired_count
