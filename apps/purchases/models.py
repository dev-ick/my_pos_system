from django.db import models


class ShopRecord(models.Model):
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField()
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True


class Supplier(ShopRecord):
    name = models.CharField(max_length=160)
    phone = models.CharField(max_length=20, null=True, blank=True)
    email = models.EmailField(max_length=254, null=True, blank=True)
    address = models.CharField(max_length=255, null=True, blank=True)
    notes = models.TextField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_supplier_client_per_shop",
            ),
        ]


class Purchase(ShopRecord):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        RECEIVED = "received", "Received"
        CANCELLED = "cancelled", "Cancelled"

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchases",
    )
    staff = models.ForeignKey(
        "staff.StaffProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchases",
    )
    status = models.CharField(max_length=20, choices=Status.choices)
    invoice_reference = models.CharField(max_length=100, null=True, blank=True)
    total_cents = models.PositiveBigIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_purchase_client_per_shop",
            ),
        ]


class PurchaseItem(ShopRecord):
    purchase = models.ForeignKey(
        Purchase,
        on_delete=models.CASCADE,
        related_name="items",
    )
    product_variant = models.ForeignKey(
        "products.ProductVariant",
        on_delete=models.PROTECT,
        related_name="purchase_items",
    )
    quantity_milli_units = models.PositiveBigIntegerField()
    purchase_price_cents = models.PositiveBigIntegerField()
    subtotal_cents = models.PositiveBigIntegerField()
    purchase_unit_name = models.CharField(max_length=80, null=True, blank=True)
    purchase_quantity_milli_units = models.PositiveBigIntegerField(null=True, blank=True)
    stock_units_per_purchase_unit_milli_units = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_purchase_item_client_per_shop",
            ),
        ]