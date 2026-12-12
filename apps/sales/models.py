import secrets

from django.db import models


def generate_payment_reference():
	return secrets.token_hex(5).upper()


class Sale(models.Model):
	class Status(models.TextChoices):
		DRAFT = "draft", "Draft"
		PAYMENT_PENDING = "payment_pending", "Payment Pending"
		COMPLETED = "completed", "Completed"
		CANCELLED = "cancelled", "Cancelled"
		REFUNDED = "refunded", "Refunded"

	class PaymentStatus(models.TextChoices):
		UNPAID = "unpaid", "Unpaid"
		PENDING = "pending", "Pending"
		PARTIAL = "partial", "Partial"
		PAID = "paid", "Paid"
		FAILED = "failed", "Failed"
		REFUNDED = "refunded", "Refunded"

	shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
	client_id = models.UUIDField()
	payment_reference = models.CharField(
		max_length=10,
		unique=True,
		default=generate_payment_reference,
		editable=False,
	)
	receipt_number = models.CharField(max_length=40, null=True, blank=True, editable=False)
	staff = models.ForeignKey(
		"staff.StaffProfile",
		on_delete=models.SET_NULL,
		null=True,
		blank=True,
		related_name="sales",
	)
	subtotal_cents = models.PositiveBigIntegerField()
	discount_cents = models.PositiveBigIntegerField(default=0)
	total_cents = models.PositiveBigIntegerField()
	status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
	payment_status = models.CharField(
		max_length=20,
		choices=PaymentStatus.choices,
		default=PaymentStatus.UNPAID,
	)
	created_at = models.DateTimeField()
	updated_at = models.DateTimeField()
	deleted_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ["-created_at"]
		constraints = [
			models.UniqueConstraint(
				fields=["shop", "client_id"],
				name="unique_sale_client_per_shop",
			),
			models.UniqueConstraint(
				fields=["shop", "receipt_number"],
				condition=models.Q(receipt_number__isnull=False),
				name="unique_sale_receipt_per_shop",
			),
			models.CheckConstraint(
				condition=models.Q(total_cents__lte=models.F("subtotal_cents")),
				name="sale_total_not_above_subtotal",
			),
		]


class SaleItem(models.Model):
	shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
	client_id = models.UUIDField()
	sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="items")
	product_variant = models.ForeignKey(
		"products.ProductVariant",
		on_delete=models.SET_NULL,
		null=True,
		blank=True,
		related_name="sale_items",
	)
	product_name_snapshot = models.CharField(max_length=200)
	variant_name_snapshot = models.CharField(max_length=200)
	sku_snapshot = models.CharField(max_length=100, null=True, blank=True)
	barcode_snapshot = models.CharField(max_length=100, null=True, blank=True)
	quantity_milli_units = models.PositiveBigIntegerField()
	unit_price_cents = models.PositiveBigIntegerField()
	unit_cost_cents = models.PositiveBigIntegerField(null=True, blank=True)
	discount_cents = models.PositiveBigIntegerField(default=0)
	subtotal_cents = models.PositiveBigIntegerField()
	created_at = models.DateTimeField()
	updated_at = models.DateTimeField()
	deleted_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ["created_at"]
		constraints = [
			models.UniqueConstraint(
				fields=["shop", "client_id"],
				name="unique_sale_item_client_per_shop",
			),
			models.CheckConstraint(
				condition=models.Q(quantity_milli_units__gt=0),
				name="sale_item_quantity_positive",
			),
			models.CheckConstraint(
				condition=models.Q(subtotal_cents__lte=models.F("unit_price_cents") * models.F("quantity_milli_units")),
				name="sale_item_subtotal_within_gross",
			),
		]


class SalesReturn(models.Model):
	class RefundMethod(models.TextChoices):
		CASH = "CASH", "Cash"
		MPESA = "MPESA", "M-Pesa"
		CARD = "CARD", "Card"
		OTHER = "OTHER", "Other"
		NONE = "NONE", "None"

	shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
	client_id = models.UUIDField()
	sale = models.ForeignKey(Sale, on_delete=models.PROTECT, related_name="returns")
	staff = models.ForeignKey(
		"staff.StaffProfile",
		on_delete=models.SET_NULL,
		null=True,
		blank=True,
		related_name="sales_returns",
	)
	cash_session = models.ForeignKey(
		"cash_management.CashSession",
		on_delete=models.PROTECT,
		null=True,
		blank=True,
		related_name="sales_returns",
	)
	refund_amount_cents = models.PositiveBigIntegerField()
	refund_method = models.CharField(max_length=10, choices=RefundMethod.choices)
	note = models.TextField(null=True, blank=True)
	created_at = models.DateTimeField()
	updated_at = models.DateTimeField()
	deleted_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ["-created_at"]
		constraints = [
			models.UniqueConstraint(
				fields=["shop", "client_id"],
				name="unique_return_client_per_shop",
			),
		]


class SalesReturnItem(models.Model):
	shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
	client_id = models.UUIDField()
	return_record = models.ForeignKey(
		SalesReturn,
		on_delete=models.CASCADE,
		related_name="items",
	)
	sale_item = models.ForeignKey(
		SaleItem,
		on_delete=models.PROTECT,
		related_name="return_items",
	)
	product_variant = models.ForeignKey(
		"products.ProductVariant",
		on_delete=models.SET_NULL,
		null=True,
		blank=True,
	)
	quantity_milli_units = models.PositiveBigIntegerField()
	refund_amount_cents = models.PositiveBigIntegerField()
	restocked = models.BooleanField(default=False)
	created_at = models.DateTimeField()
	updated_at = models.DateTimeField()
	deleted_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ["created_at"]
		constraints = [
			models.UniqueConstraint(
				fields=["shop", "client_id"],
				name="unique_return_item_client_per_shop",
			),
			models.CheckConstraint(
				condition=models.Q(quantity_milli_units__gt=0),
				name="return_item_quantity_positive",
			),
		]
