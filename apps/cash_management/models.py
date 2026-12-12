import uuid

from django.conf import settings
from django.db import models


class CashSession(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField()
    device_id = models.UUIDField()
    staff = models.ForeignKey(
        "staff.StaffProfile",
        on_delete=models.PROTECT,
        related_name="cash_sessions_opened",
    )
    opening_float_cents = models.PositiveBigIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    closed_by = models.ForeignKey(
        "staff.StaffProfile",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cash_sessions_closed",
    )
    counted_cash_cents = models.PositiveBigIntegerField(null=True, blank=True)
    expected_cash_cents = models.PositiveBigIntegerField(null=True, blank=True)
    variance_cents = models.BigIntegerField(null=True, blank=True)
    opened_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_cash_session_client_per_shop",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status="open",
                    closed_at__isnull=True,
                    closed_by__isnull=True,
                    counted_cash_cents__isnull=True,
                    expected_cash_cents__isnull=True,
                    variance_cents__isnull=True,
                )
                | models.Q(
                    status="closed",
                    closed_at__isnull=False,
                    closed_by__isnull=False,
                    counted_cash_cents__isnull=False,
                    expected_cash_cents__isnull=False,
                    variance_cents__isnull=False,
                ),
                name="cash_session_status_matches_closure",
            ),
        ]


class CashMovement(models.Model):
    class MovementType(models.TextChoices):
        CASH_SALE = "CASH_SALE", "Cash sale"
        CASH_REFUND = "CASH_REFUND", "Cash refund"
        EXPENSE_PAYMENT = "EXPENSE_PAYMENT", "Expense payment"
        EXPENSE_REVERSAL = "EXPENSE_REVERSAL", "Expense payment reversal"
        OWNER_CASH_IN = "OWNER_CASH_IN", "Owner cash added"
        OTHER_CASH_IN = "OTHER_CASH_IN", "Other cash in"
        OTHER_CASH_OUT = "OTHER_CASH_OUT", "Other cash out"

    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField(default=uuid.uuid4)
    cash_session = models.ForeignKey(
        CashSession,
        on_delete=models.PROTECT,
        related_name="movements",
    )
    staff = models.ForeignKey(
        "staff.StaffProfile",
        on_delete=models.PROTECT,
        related_name="cash_movements",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_cash_movements",
    )
    payment = models.ForeignKey(
        "payments.Payment",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cash_movements",
    )
    sales_return = models.ForeignKey(
        "sales.SalesReturn",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cash_movements",
    )
    expense_payment = models.OneToOneField(
        "expenses.ExpensePayment",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cash_movement",
    )
    expense_reversal = models.OneToOneField(
        "expenses.ExpensePaymentReversal",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cash_movement",
    )
    movement_type = models.CharField(max_length=20, choices=MovementType.choices)
    amount_cents = models.PositiveBigIntegerField()
    tendered_cents = models.PositiveBigIntegerField(null=True, blank=True)
    change_cents = models.PositiveBigIntegerField(null=True, blank=True)
    note = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_cash_movement_client_per_shop",
            ),
            models.CheckConstraint(
                condition=models.Q(amount_cents__gt=0),
                name="cash_movement_amount_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        movement_type="CASH_SALE",
                        payment__isnull=False,
                        sales_return__isnull=True,
                        expense_payment__isnull=True,
                        expense_reversal__isnull=True,
                    )
                    | models.Q(
                        movement_type="CASH_REFUND",
                        payment__isnull=True,
                        sales_return__isnull=False,
                        expense_payment__isnull=True,
                        expense_reversal__isnull=True,
                    )
                    | models.Q(
                        movement_type="EXPENSE_PAYMENT",
                        payment__isnull=True,
                        sales_return__isnull=True,
                        expense_payment__isnull=False,
                        expense_reversal__isnull=True,
                    )
                    | models.Q(
                        movement_type="EXPENSE_REVERSAL",
                        payment__isnull=True,
                        sales_return__isnull=True,
                        expense_payment__isnull=True,
                        expense_reversal__isnull=False,
                    )
                    | models.Q(
                        movement_type__in=[
                            "OWNER_CASH_IN",
                            "OTHER_CASH_IN",
                            "OTHER_CASH_OUT",
                        ],
                        payment__isnull=True,
                        sales_return__isnull=True,
                        expense_payment__isnull=True,
                        expense_reversal__isnull=True,
                    )
                ),
                name="cash_movement_links_match_type",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(tendered_cents__isnull=True, change_cents__isnull=True)
                    | models.Q(
                        movement_type="CASH_SALE",
                        tendered_cents__gte=models.F("amount_cents"),
                        change_cents=models.F("tendered_cents") - models.F("amount_cents"),
                    )
                ),
                name="cash_movement_tender_matches_change",
            ),
        ]
