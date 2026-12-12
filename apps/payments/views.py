from decimal import Decimal, InvalidOperation
from datetime import timedelta
import secrets

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import permissions, response, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.accounts.permissions import (
	OWNER_MANAGER_ROLES,
	SHOP_ROLES,
	ShopRolePermission,
)
from apps.sales.models import Sale
from apps.shops.models import Shop

from .daraja import (
	DarajaError,
	normalize_phone,
	register_c2b_urls,
	request_stk_push,
)
from .models import C2BReceipt, Payment
from .services import expire_stk_payments
from .serializers import (
	C2BReceiptVerificationInputSerializer,
	PaymentOutputSerializer,
	PaymentSyncSerializer,
	StkPushInputSerializer,
)


def _completed_amount(sale):
	confirmed = Payment.objects.filter(
		sale=sale,
		status=Payment.Status.COMPLETED,
		deleted_at__isnull=True,
	).exclude(
		method__in=[Payment.Method.MPESA, Payment.Method.MPESA_C2B],
		source=Payment.Source.LOCAL,
	)
	return sum(confirmed.values_list("amount_cents", flat=True))


def _callback_is_authorized(request):
	expected = settings.MPESA_CALLBACK_TOKEN
	supplied = request.query_params.get("token", "")
	return bool(expected and supplied) and secrets.compare_digest(expected, supplied)


class PaymentSyncView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"GET": SHOP_ROLES, "POST": SHOP_ROLES}

	def get(self, request):
		expire_stk_payments()
		shop = self._shop(request)
		payments = Payment.objects.filter(shop=shop).select_related("sale")
		return response.Response(
			{"payments": PaymentOutputSerializer(payments, many=True).data}
		)

	def post(self, request):
		expire_stk_payments()
		shop = self._shop(request)
		serializer = PaymentSyncSerializer(data=request.data, context={"shop": shop})
		serializer.is_valid(raise_exception=True)
		result = serializer.save()
		record_event(
			shop=shop,
			actor=request.user,
			event_type="payments.synced",
			entity_type="payments",
			metadata=result,
		)
		payments = Payment.objects.filter(shop=shop).select_related("sale")
		return response.Response(
			{
				"synced": result,
				"payments": PaymentOutputSerializer(payments, many=True).data,
			},
			status=status.HTTP_200_OK,
		)

	@staticmethod
	def _shop(request):
		shop = request.user.shop
		if shop is None or not shop.is_active:
			raise NotFound("No active shop is attached to this account.")
		return shop


class StkPushView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"POST": SHOP_ROLES}

	def post(self, request):
		expire_stk_payments()
		shop = PaymentSyncView._shop(request)
		serializer = StkPushInputSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		client_id = serializer.validated_data["id"]
		try:
			sale = Sale.objects.get(
				shop=shop,
				client_id=serializer.validated_data["sale_id"],
			)
		except Sale.DoesNotExist as error:
			raise NotFound("The sale does not belong to this shop.") from error

		existing = Payment.objects.filter(shop=shop, client_id=client_id).first()
		if existing is not None:
			if existing.sale_id != sale.id or existing.source != Payment.Source.DARAJA_STK:
				raise ValidationError({"id": "This payment ID is already in use."})
			return response.Response(PaymentOutputSerializer(existing).data, status=202)
		if sale.status not in (Sale.Status.DRAFT, Sale.Status.PAYMENT_PENDING):
			raise ValidationError({"sale_id": "This sale cannot accept payment."})
		if sale.total_cents <= 0:
			raise ValidationError({"sale_id": "A zero-value sale cannot be paid."})
		if sale.total_cents % 100:
			raise ValidationError(
				{"sale_id": "M-Pesa STK supports whole-shilling amounts only."}
			)
		outstanding = sale.total_cents - _completed_amount(sale)
		if outstanding <= 0 or outstanding % 100:
			raise ValidationError({"sale_id": "No whole-shilling balance is due."})
		if Payment.objects.filter(
			sale=sale,
			source=Payment.Source.DARAJA_STK,
			status=Payment.Status.PENDING,
			deleted_at__isnull=True,
		).exists():
			raise ValidationError({"sale_id": "This sale already has a pending STK request."})
		phone = normalize_phone(serializer.validated_data["phone_number"])
		now = timezone.now()
		payment = Payment.objects.create(
			shop=shop,
			client_id=client_id,
			sale=sale,
			amount_cents=outstanding,
			method=Payment.Method.MPESA,
			status=Payment.Status.PENDING,
			source=Payment.Source.DARAJA_STK,
			phone_number=phone,
			stk_expires_at=now + timedelta(
				seconds=settings.MPESA_STK_TIMEOUT_SECONDS
			),
			created_at=now,
			updated_at=now,
		)
		try:
			provider_result = request_stk_push(
				sale=sale,
				payment=payment,
				phone_number=phone,
			)
		except DarajaError as error:
			payment.status = Payment.Status.FAILED
			payment.updated_at = timezone.now()
			payment.save(update_fields=["status", "updated_at"])
			raise ValidationError({"mpesa": str(error)}) from error

		payment.merchant_request_id = provider_result.get("MerchantRequestID")
		payment.checkout_request_id = provider_result.get("CheckoutRequestID")
		payment.callback_payload = {"request": provider_result}
		payment.updated_at = timezone.now()
		payment.stk_expires_at = payment.updated_at + timedelta(
			seconds=settings.MPESA_STK_TIMEOUT_SECONDS
		)
		payment.save(
			update_fields=[
				"merchant_request_id",
				"checkout_request_id",
				"callback_payload",
				"stk_expires_at",
				"updated_at",
			]
		)
		record_event(
			shop=shop,
			actor=request.user,
			event_type="payment.stk_initiated",
			entity_type="payment",
			entity_client_id=payment.client_id,
			metadata={"amount_cents": payment.amount_cents},
		)
		sale.status = Sale.Status.PAYMENT_PENDING
		sale.payment_status = Sale.PaymentStatus.PENDING
		sale.updated_at = payment.updated_at
		sale.save(update_fields=["status", "payment_status", "updated_at"])
		return response.Response(PaymentOutputSerializer(payment).data, status=202)


class C2BUrlRegistrationView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"POST": {"OWNER"}}

	def post(self, request):
		shop = PaymentSyncView._shop(request)
		if request.user.role != "OWNER":
			raise ValidationError("Only the shop owner can register M-Pesa URLs.")
		if not shop.mpesa_till_number:
			raise ValidationError("Set the shop's M-Pesa shortcode first.")
		try:
			result = register_c2b_urls(shortcode=shop.mpesa_till_number)
		except DarajaError as error:
			raise ValidationError({"mpesa": str(error)}) from error
		return response.Response({"registered": True, "provider": result})


class C2BReceiptVerificationView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"POST": SHOP_ROLES}

	def post(self, request):
		shop = PaymentSyncView._shop(request)
		serializer = C2BReceiptVerificationInputSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		payment_id = serializer.validated_data["payment_id"]
		sale_id = serializer.validated_data["sale_id"]
		receipt_number = serializer.validated_data["receipt_number"]
		try:
			with transaction.atomic():
				sale = Sale.objects.select_for_update().get(
					shop=shop,
					client_id=sale_id,
					deleted_at__isnull=True,
				)
				receipt = C2BReceipt.objects.select_for_update().filter(
					shop=shop,
					business_shortcode=shop.mpesa_till_number,
					transaction_id=receipt_number,
				).first()
				if receipt is None:
					raise NotFound(
						"Safaricom has not sent that receipt to the POS yet. Check the code and try again."
					)
				if receipt.matched_payment_id is not None:
					payment = receipt.matched_payment
					if (
						payment.sale_id == sale.id
						and payment.client_id == payment_id
						and payment.status == Payment.Status.COMPLETED
					):
						return response.Response(
							{
								"verified": True,
								"payment": PaymentOutputSerializer(payment).data,
							}
						)
					raise ValidationError(
						{"receipt_number": "This M-Pesa receipt has already been used."}
					)
				if sale.status not in (
					Sale.Status.DRAFT,
					Sale.Status.PAYMENT_PENDING,
				):
					raise ValidationError(
						{"sale_id": "This sale is not awaiting payment."}
					)
				outstanding = sale.total_cents - _completed_amount(sale)
				if receipt.amount_cents != outstanding:
					raise ValidationError(
						{
							"receipt_number": (
								"The Safaricom-confirmed amount does not match "
								"the outstanding sale balance."
							)
						}
					)
				payment = Payment.objects.select_for_update().filter(
					shop=shop,
					client_id=payment_id,
				).first()
				if (
					payment is None
					or payment.sale_id != sale.id
					or payment.method != Payment.Method.MPESA_C2B
					or payment.status != Payment.Status.PENDING
					or payment.source != Payment.Source.LOCAL
					or payment.amount_cents != outstanding
				):
					raise ValidationError(
						{"payment_id": "The pending C2B payment does not match this sale."}
					)
				now = timezone.now()
				payment.method = Payment.Method.MPESA
				payment.status = Payment.Status.COMPLETED
				payment.source = Payment.Source.DARAJA_C2B
				payment.reference = receipt.transaction_id
				payment.phone_number = receipt.phone_number or None
				payment.provider_receipt_number = receipt.transaction_id
				payment.callback_payload = receipt.callback_payload
				payment.updated_at = now
				payment.save()
				receipt.matched_payment = payment
				receipt.save(update_fields=["matched_payment"])
				sale.status = Sale.Status.COMPLETED
				sale.payment_status = Sale.PaymentStatus.PAID
				sale.updated_at = now
				sale.save(update_fields=["status", "payment_status", "updated_at"])
				record_event(
					shop=shop,
					actor=request.user,
					event_type="payment.c2b_verified",
					entity_type="payment",
					entity_client_id=payment.client_id,
					metadata={"amount_cents": payment.amount_cents},
				)
		except Sale.DoesNotExist as error:
			raise NotFound("The sale does not belong to this shop.") from error
		except IntegrityError as error:
			raise ValidationError(
				{"receipt_number": "This M-Pesa receipt has already been used."}
			) from error
		return response.Response(
			{
				"verified": True,
				"payment": PaymentOutputSerializer(payment).data,
			}
		)


class StkCallbackView(APIView):
	authentication_classes = []
	permission_classes = [permissions.AllowAny]

	def post(self, request):
		if not _callback_is_authorized(request):
			return response.Response({"detail": "Not found."}, status=404)
		expire_stk_payments()
		callback = (
			request.data.get("Body", {}).get("stkCallback", {})
			if isinstance(request.data, dict)
			else {}
		)
		checkout_id = callback.get("CheckoutRequestID")
		if not checkout_id:
			return response.Response({"detail": "Invalid callback."}, status=400)
		with transaction.atomic():
			payment = Payment.objects.select_for_update().filter(
				checkout_request_id=checkout_id,
				source=Payment.Source.DARAJA_STK,
			).first()
			if payment is None:
				return response.Response({"ResultCode": 0, "ResultDesc": "Accepted"})
			timeout_recorded = (
				payment.status == Payment.Status.FAILED
				and isinstance(payment.callback_payload, dict)
				and isinstance(payment.callback_payload.get("timeout"), dict)
			)
			result_code = callback.get("ResultCode")
			if payment.status != Payment.Status.PENDING and not (
				timeout_recorded and result_code in (0, "0")
			):
				return response.Response({"ResultCode": 0, "ResultDesc": "Already processed"})
			metadata = {
				entry.get("Name"): entry.get("Value")
				for entry in callback.get("CallbackMetadata", {}).get("Item", [])
				if isinstance(entry, dict) and entry.get("Name")
			}
			if result_code in (0, "0"):
				amount_cents = int(Decimal(str(metadata.get("Amount", 0))) * 100)
				receipt = metadata.get("MpesaReceiptNumber")
				callback_phone = metadata.get("PhoneNumber")
				if (
					amount_cents != payment.amount_cents
					or not receipt
					or normalize_phone(str(callback_phone or ""))
					!= payment.phone_number
				):
					result_code = 1
				else:
					payment.provider_receipt_number = receipt
					payment.reference = payment.provider_receipt_number
					payment.status = Payment.Status.COMPLETED
			if result_code not in (0, "0"):
				payment.status = Payment.Status.FAILED
			payment.callback_payload = request.data
			payment.updated_at = timezone.now()
			payment.save()
			record_event(
				shop=payment.shop,
				event_type=f"payment.stk_{payment.status}",
				entity_type="payment",
				entity_client_id=payment.client_id,
				metadata={"amount_cents": payment.amount_cents},
			)
			sale = payment.sale
			if payment.status == Payment.Status.COMPLETED:
				sale.status = Sale.Status.COMPLETED
				sale.payment_status = Sale.PaymentStatus.PAID
			else:
				sale.status = Sale.Status.CANCELLED
				sale.payment_status = Sale.PaymentStatus.FAILED
			sale.updated_at = payment.updated_at
			sale.save(update_fields=["status", "payment_status", "updated_at"])
		return response.Response({"ResultCode": 0, "ResultDesc": "Accepted"})


class C2BValidationView(APIView):
	authentication_classes = []
	permission_classes = [permissions.AllowAny]

	def post(self, request):
		if not _callback_is_authorized(request):
			return response.Response({"ResultCode": 1, "ResultDesc": "Rejected"})
		try:
			_shop_for_shortcode(request.data.get("BusinessShortCode", ""))
			amount_cents = _c2b_amount_cents(request.data.get("TransAmount"))
			if amount_cents <= 0:
				raise ValueError("Invalid M-Pesa amount.")
		except (Shop.DoesNotExist, ValidationError, ValueError):
			return response.Response({"ResultCode": 1, "ResultDesc": "Rejected"})
		return response.Response({"ResultCode": 0, "ResultDesc": "Accepted"})


class C2BConfirmationView(APIView):
	authentication_classes = []
	permission_classes = [permissions.AllowAny]

	def post(self, request):
		if not _callback_is_authorized(request):
			return response.Response({"ResultCode": 1, "ResultDesc": "Rejected"})
		transaction_id = str(request.data.get("TransID", "")).strip().upper()
		shortcode = str(request.data.get("BusinessShortCode", "")).strip()
		if not transaction_id or len(transaction_id) > 100:
			return response.Response({"ResultCode": 1, "ResultDesc": "Rejected"})
		try:
			with transaction.atomic():
				shop = _shop_for_shortcode(shortcode)
				amount_cents = _c2b_amount_cents(request.data.get("TransAmount"))
				if amount_cents <= 0:
					return response.Response(
						{"ResultCode": 1, "ResultDesc": "Rejected"}
					)
				receipt = C2BReceipt.objects.select_for_update().filter(
					transaction_id=transaction_id,
				).first()
				if receipt is not None:
					if (
						receipt.shop_id != shop.id
						or receipt.amount_cents != amount_cents
					):
						return response.Response(
							{"ResultCode": 1, "ResultDesc": "Rejected"}
						)
					return response.Response(
						{"ResultCode": 0, "ResultDesc": "Already processed"}
					)
				C2BReceipt.objects.create(
					shop=shop,
					transaction_id=transaction_id,
					business_shortcode=shortcode,
					amount_cents=amount_cents,
					phone_number=str(request.data.get("MSISDN", "")).strip()[:20],
					bill_reference=str(
						request.data.get("BillRefNumber", "")
					).strip()[:100],
					callback_payload=request.data,
				)
		except (Shop.DoesNotExist, ValidationError, ValueError):
			return response.Response({"ResultCode": 1, "ResultDesc": "Rejected"})
		except IntegrityError:
			return response.Response({"ResultCode": 0, "ResultDesc": "Already processed"})
		record_event(
			shop=shop,
			event_type="payment.c2b_received",
			entity_type="mpesa_c2b_receipt",
			metadata={"amount_cents": amount_cents},
		)
		return response.Response({"ResultCode": 0, "ResultDesc": "Accepted"})


def _shop_for_shortcode(shortcode):
	shops = Shop.objects.filter(
		mpesa_till_number=str(shortcode).strip(),
		is_active=True,
	)
	if shops.count() != 1:
		raise Shop.DoesNotExist
	return shops.get()


def _c2b_amount_cents(value):
	try:
		amount = Decimal(str(value))
	except InvalidOperation as error:
		raise ValueError("Invalid M-Pesa amount.") from error
	if amount <= 0 or amount * 100 != (amount * 100).to_integral_value():
		raise ValueError("Invalid M-Pesa amount.")
	return int(amount * 100)
