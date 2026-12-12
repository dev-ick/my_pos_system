from decimal import Decimal
import uuid

from django.core.validators import MinValueValidator
from django.db import models


class Inventory(models.Model):
    product = models.OneToOneField(
        "products.Product",
        on_delete=models.CASCADE,
        related_name="inventory",
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        default=Decimal("0.000"),
        validators=[
            MinValueValidator(Decimal("0.000")),
        ],
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    def __str__(self):
        return f"{self.product.name} - {self.quantity}"


class InventoryTransaction(models.Model):

    class TransactionType(models.TextChoices):
        STOCK_IN = "STOCK_IN", "Stock In"
        SALE = "SALE", "Sale"
        RETURN = "RETURN", "Customer Return"
        DAMAGE = "DAMAGE", "Damaged"
        ADJUSTMENT = "ADJUSTMENT", "Adjustment"

    inventory = models.ForeignKey(
        Inventory,
        on_delete=models.CASCADE,
        related_name="transactions",
    )

    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionType.choices,
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    quantity_before = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    quantity_after = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    reference = models.CharField(
        max_length=100,
        blank=True,
    )

    note = models.TextField(
        blank=True,
    )

    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_transactions",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return (
            f"{self.inventory.product.name} - "
            f"{self.transaction_type} - "
            f"{self.quantity}"
        )


class VariantInventory(models.Model):
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField()
    product_variant = models.ForeignKey(
        "products.ProductVariant",
        on_delete=models.PROTECT,
        related_name="stock_balances",
    )
    quantity_milli_units = models.PositiveBigIntegerField(default=0)
    reorder_level_milli_units = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_inventory_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "product_variant"],
                name="unique_inventory_variant_per_shop",
            ),
        ]


class RestockRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        related_name="restock_requests",
    )
    product_variant = models.ForeignKey(
        "products.ProductVariant",
        on_delete=models.PROTECT,
        related_name="restock_requests",
    )
    requested_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="restock_requests",
    )
    batch_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    reviewed_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reviewed_restock_requests",
    )
    order_purchase = models.ForeignKey(
        "purchases.Purchase",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="restock_requests",
    )
    order_item = models.ForeignKey(
        "purchases.PurchaseItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="restock_requests",
    )
    quantity_milli_units = models.PositiveBigIntegerField()
    note = models.CharField(max_length=500, blank=True)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "batch_id", "product_variant"],
                name="unique_restock_variant_per_batch",
            ),
        ]


class StockMovement(models.Model):
    class TransactionType(models.TextChoices):
        OPENING_BALANCE = "OPENING_BALANCE", "Opening Balance"
        PURCHASE = "PURCHASE", "Purchase"
        SALE = "SALE", "Sale"
        SALE_RETURN = "SALE_RETURN", "Sale Return"
        DAMAGE = "DAMAGE", "Damage"
        LOSS = "LOSS", "Loss"
        ADJUSTMENT = "ADJUSTMENT", "Adjustment"
        STOCK_COUNT = "STOCK_COUNT", "Stock Count"
        TRANSFER_IN = "TRANSFER_IN", "Transfer In"
        TRANSFER_OUT = "TRANSFER_OUT", "Transfer Out"

    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField()
    product_variant = models.ForeignKey(
        "products.ProductVariant",
        on_delete=models.PROTECT,
        related_name="stock_movements",
    )
    sale_client_id = models.UUIDField(null=True, blank=True)
    sale_item_client_id = models.UUIDField(null=True, blank=True)
    purchase_client_id = models.UUIDField(null=True, blank=True)
    staff_client_id = models.UUIDField(null=True, blank=True)
    transaction_type = models.CharField(max_length=20, choices=TransactionType.choices)
    quantity_milli_units = models.PositiveBigIntegerField()
    quantity_before_milli_units = models.PositiveBigIntegerField()
    quantity_after_milli_units = models.PositiveBigIntegerField()
    reference = models.CharField(max_length=100, null=True, blank=True)
    note = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_stock_movement_client_per_shop",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity_milli_units__gt=0),
                name="stock_movement_quantity_positive",
            ),
        ]