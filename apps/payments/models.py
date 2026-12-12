from django.db import models


class Payment(models.Model):
	class Method(models.TextChoices):
		CASH = "CASH", "Cash"
		MPESA = "MPESA", "M-Pesa"
		MPESA_C2B = "MPESA_C2B", "M-Pesa C2B verification pending"
		CARD = "CARD", "Card"
		OTHER = "OTHER", "Other"

	class Status(models.TextChoices):
		PENDING = "pending", "Pending"
		COMPLETED = "completed", "Completed"
		FAILED = "failed", "Failed"
		CANCELLED = "cancelled", "Cancelled"
		REFUNDED = "refunded", "Refunded"

	class Source(models.TextChoices):
		LOCAL = "local", "Local Sync"
		DARAJA_STK = "daraja_stk", "Daraja STK"
		DARAJA_C2B = "daraja_c2b", "Daraja C2B"

	shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
	client_id = models.UUIDField()
	sale = models.ForeignKey(
		"sales.Sale",
		on_delete=models.PROTECT,
		related_name="payments",
	)
	cash_session = models.ForeignKey(
		"cash_management.CashSession",
		on_delete=models.PROTECT,
		null=True,
		blank=True,
		related_name="payments",
	)
	amount_cents = models.PositiveBigIntegerField()
	cash_tendered_cents = models.PositiveBigIntegerField(null=True, blank=True)
	change_given_cents = models.PositiveBigIntegerField(null=True, blank=True)
	method = models.CharField(max_length=10, choices=Method.choices)
	reference = models.CharField(max_length=100, null=True, blank=True)
	status = models.CharField(max_length=12, choices=Status.choices)
	source = models.CharField(
		max_length=12,
		choices=Source.choices,
		default=Source.LOCAL,
	)
	phone_number = models.CharField(max_length=20, null=True, blank=True)
	merchant_request_id = models.CharField(max_length=100, null=True, blank=True)
	checkout_request_id = models.CharField(max_length=100, null=True, blank=True)
	provider_receipt_number = models.CharField(max_length=100, null=True, blank=True)
	callback_payload = models.JSONField(null=True, blank=True)
	stk_expires_at = models.DateTimeField(null=True, blank=True)
	created_at = models.DateTimeField()
	updated_at = models.DateTimeField()
	deleted_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ["created_at"]
		constraints = [
			models.UniqueConstraint(
				fields=["shop", "client_id"],
				name="unique_payment_client_per_shop",
			),
			models.UniqueConstraint(
				fields=["checkout_request_id"],
				condition=models.Q(checkout_request_id__isnull=False),
				name="unique_payment_checkout_request",
			),
			models.UniqueConstraint(
				fields=["provider_receipt_number"],
				condition=models.Q(provider_receipt_number__isnull=False),
				name="unique_payment_provider_receipt",
			),
			models.CheckConstraint(
				condition=models.Q(cash_tendered_cents__isnull=True, change_given_cents__isnull=True)
				| models.Q(
					method="CASH",
					cash_tendered_cents__gte=models.F("amount_cents"),
					change_given_cents=models.F("cash_tendered_cents") - models.F("amount_cents"),
				),
				name="payment_cash_tender_matches_change",
			),
		]


class C2BReceipt(models.Model):
	shop = models.ForeignKey(
		"shops.Shop",
		on_delete=models.CASCADE,
		related_name="mpesa_c2b_receipts",
	)
	transaction_id = models.CharField(max_length=100, unique=True)
	business_shortcode = models.CharField(max_length=20)
	amount_cents = models.PositiveBigIntegerField()
	phone_number = models.CharField(max_length=20, blank=True)
	bill_reference = models.CharField(max_length=100, blank=True)
	callback_payload = models.JSONField()
	received_at = models.DateTimeField(auto_now_add=True)
	matched_payment = models.OneToOneField(
		Payment,
		on_delete=models.PROTECT,
		null=True,
		blank=True,
		related_name="c2b_receipt",
	)

	class Meta:
		ordering = ["-received_at"]
