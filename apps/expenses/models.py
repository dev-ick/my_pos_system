import uuid
from pathlib import Path

from django.conf import settings
from django.db import models
from django.utils import timezone


class ExpenseCategory(models.Model):
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    name = models.CharField(max_length=80)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "name"],
                name="unique_expense_category_per_shop",
            ),
        ]


class ExpensePeriod(models.Model):
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    closed_at = models.DateTimeField(null=True, blank=True)
    report_snapshot = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-year", "-month"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "year", "month"],
                name="unique_expense_period_per_shop",
            ),
            models.CheckConstraint(
                condition=models.Q(month__gte=1, month__lte=12),
                name="expense_period_month_valid",
            ),
        ]


class Expense(models.Model):
    class ApprovalStatus(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        PENDING_APPROVAL = "PENDING_APPROVAL", "Pending approval"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        CANCELLED = "CANCELLED", "Cancelled"

    class PaymentMethod(models.TextChoices):
        CASH = "CASH", "Cash"
        MPESA = "MPESA", "M-Pesa"
        CARD = "CARD", "Card"
        OTHER = "OTHER", "Other"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    source_expense = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="current_period_adjustments",
    )
    category_record = models.ForeignKey(
        ExpenseCategory,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="expenses",
    )
    recurring_expense = models.ForeignKey(
        "RecurringExpense",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="generated_expenses",
    )
    recurrence_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shop_expenses",
    )
    title = models.CharField(max_length=160)
    category = models.CharField(max_length=80)
    description = models.TextField(blank=True)
    supplier = models.CharField(max_length=160, blank=True)
    amount_cents = models.PositiveBigIntegerField()
    payment_method = models.CharField(
        max_length=10,
        choices=PaymentMethod.choices,
        default=PaymentMethod.CASH,
    )
    expense_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True)
    approval_status = models.CharField(
        max_length=20,
        choices=ApprovalStatus.choices,
        default=ApprovalStatus.PENDING_APPROVAL,
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_expenses",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["shop", "created_at"]),
            models.Index(fields=["shop", "expense_date"]),
            models.Index(fields=["shop", "approval_status"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0),
                name="expense_amount_positive",
            ),
            models.UniqueConstraint(
                fields=["recurring_expense", "recurrence_date"],
                condition=models.Q(recurrence_date__isnull=False),
                name="unique_expense_recurrence_occurrence",
            ),
        ]


class ExpenseCarryForward(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    period = models.ForeignKey(
        ExpensePeriod,
        on_delete=models.PROTECT,
        related_name="carry_forwards",
    )
    expense = models.ForeignKey(
        Expense,
        on_delete=models.PROTECT,
        related_name="carry_forwards",
    )
    amount_cents = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["expense__expense_date", "expense__title"]
        constraints = [
            models.UniqueConstraint(
                fields=["period", "expense"],
                name="unique_expense_carry_forward_per_period",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0),
                name="expense_carry_forward_amount_positive",
            ),
        ]


def expense_attachment_upload_to(instance, filename):
    extension = Path(filename).suffix.lower()
    return (
        f"expenses/{instance.expense.shop.client_id}/"
        f"{instance.expense_id}/{uuid.uuid4().hex}{extension}"
    )


class ExpenseAttachment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    expense = models.ForeignKey(
        Expense,
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    file = models.FileField(upload_to=expense_attachment_upload_to)
    original_filename = models.CharField(max_length=180)
    content_type = models.CharField(max_length=40)
    file_size = models.PositiveIntegerField()
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="expense_attachments",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class ExpensePayment(models.Model):
    class Method(models.TextChoices):
        CASH = "CASH", "Cash"
        MPESA = "MPESA", "M-Pesa"

    class VerificationStatus(models.TextChoices):
        MANUAL = "MANUAL", "Manually recorded"
        PENDING = "PENDING", "Pending provider verification"
        VERIFIED = "VERIFIED", "Provider verified"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    expense = models.ForeignKey(
        Expense,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    client_id = models.UUIDField(default=uuid.uuid4)
    payment_date = models.DateField()
    amount_cents = models.PositiveBigIntegerField()
    method = models.CharField(max_length=5, choices=Method.choices)
    reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    provider = models.CharField(max_length=40, blank=True)
    provider_transaction_id = models.CharField(max_length=120, blank=True)
    verification_status = models.CharField(
        max_length=10,
        choices=VerificationStatus.choices,
        default=VerificationStatus.MANUAL,
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="recorded_expense_payments",
    )
    request = models.OneToOneField(
        "ExpensePaymentRequest",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="posted_payment",
    )
    carry_forward = models.ForeignKey(
        ExpenseCarryForward,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-payment_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_expense_payment_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "provider_transaction_id"],
                condition=~models.Q(provider_transaction_id=""),
                name="unique_expense_provider_transaction_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "reference"],
                condition=models.Q(method="MPESA") & ~models.Q(reference=""),
                name="unique_expense_mpesa_reference_per_shop",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0),
                name="expense_payment_amount_positive",
            ),
        ]


class ExpensePaymentRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        CONFIRMED = "CONFIRMED", "Confirmed"
        REJECTED = "REJECTED", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField(default=uuid.uuid4)
    expense = models.ForeignKey(
        Expense,
        on_delete=models.PROTECT,
        related_name="payment_requests",
    )
    amount_cents = models.PositiveBigIntegerField()
    payment_date = models.DateField()
    reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="expense_payment_requests",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_expense_payment_requests",
    )
    review_reason = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_expense_payment_request_client_per_shop",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0),
                name="expense_payment_request_amount_positive",
            ),
        ]


class ExpensePaymentReversal(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    client_id = models.UUIDField(default=uuid.uuid4)
    payment = models.ForeignKey(
        ExpensePayment,
        on_delete=models.PROTECT,
        related_name="reversals",
    )
    amount_cents = models.PositiveBigIntegerField()
    reason = models.TextField()
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="expense_payment_reversals",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["payment", "client_id"],
                name="unique_expense_payment_reversal_client",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0),
                name="expense_payment_reversal_amount_positive",
            ),
        ]


class ExpenseActivity(models.Model):
    class EventType(models.TextChoices):
        SELF_AUTHORIZED = "SELF_AUTHORIZED", "Manager self-authorized"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        RESUBMITTED = "RESUBMITTED", "Resubmitted"
        DRAFT_SAVED = "DRAFT_SAVED", "Draft saved"
        DRAFT_SUBMITTED = "DRAFT_SUBMITTED", "Draft submitted"
        CANCELLED = "CANCELLED", "Cancelled"
        ATTACHMENT_ADDED = "ATTACHMENT_ADDED", "Attachment added"
        ATTACHMENT_REMOVED = "ATTACHMENT_REMOVED", "Attachment removed"
        PAYMENT_POSTED = "PAYMENT_POSTED", "Payment posted"
        PAYMENT_REQUESTED = "PAYMENT_REQUESTED", "Payment request submitted"
        PAYMENT_REQUEST_REJECTED = "PAYMENT_REQUEST_REJECTED", "Payment request rejected"
        PAYMENT_REVERSED = "PAYMENT_REVERSED", "Payment reversed"
        MATERIAL_EDIT = "MATERIAL_EDIT", "Material edit requires approval"

    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    expense = models.ForeignKey(
        Expense,
        on_delete=models.PROTECT,
        related_name="activities",
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="expense_activities",
    )
    payment = models.ForeignKey(
        ExpensePayment,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="activities",
    )
    payment_request = models.ForeignKey(
        ExpensePaymentRequest,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="activities",
    )
    reversal = models.ForeignKey(
        ExpensePaymentReversal,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="activities",
    )
    reason = models.TextField(blank=True)
    before_after = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class ExpenseNotification(models.Model):
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="expense_notifications",
    )
    expense = models.ForeignKey(
        Expense,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    event_type = models.CharField(max_length=40)
    idempotency_key = models.CharField(max_length=180)
    message = models.CharField(max_length=240)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "idempotency_key"],
                name="unique_expense_notification_recipient_key",
            ),
        ]


class RecurringExpense(models.Model):
    class Frequency(models.TextChoices):
        WEEKLY = "WEEKLY", "Weekly"
        MONTHLY = "MONTHLY", "Monthly"
        QUARTERLY = "QUARTERLY", "Quarterly"
        YEARLY = "YEARLY", "Yearly"

    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    title = models.CharField(max_length=160)
    category = models.CharField(max_length=80)
    description = models.TextField(blank=True)
    supplier = models.CharField(max_length=160, blank=True)
    amount_cents = models.PositiveBigIntegerField()
    frequency = models.CharField(max_length=10, choices=Frequency.choices)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    next_generation_date = models.DateField()
    due_days_after = models.PositiveSmallIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="recurring_expenses",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["next_generation_date", "title"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0),
                name="recurring_expense_amount_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__isnull=True)
                | models.Q(end_date__gte=models.F("start_date")),
                name="recurring_expense_end_after_start",
            ),
        ]
