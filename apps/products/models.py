from decimal import Decimal
import uuid

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class ShopScopedRecord(models.Model):
    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
    )
    client_id = models.UUIDField(default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True


class Brand(ShopScopedRecord):
    name = models.CharField(max_length=120)
    description = models.TextField(null=True, blank=True)
    image_url = models.URLField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_brand_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "name"],
                name="unique_brand_name_per_shop",
            ),
        ]
        ordering = ["name"]

    def __str__(self):
        return self.name


class ProductType(ShopScopedRecord):
    name = models.CharField(max_length=80)
    description = models.TextField(null=True, blank=True)
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        related_name="children",
        null=True,
        blank=True,
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_product_type_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "name"],
                condition=models.Q(parent__isnull=True),
                name="unique_root_product_type_name_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "parent", "name"],
                condition=models.Q(parent__isnull=False),
                name="unique_child_product_type_name_per_parent_per_shop",
            ),
        ]
        ordering = ["name"]

    def __str__(self):
        return self.name


class PackagingType(ShopScopedRecord):
    name = models.CharField(max_length=80)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_packaging_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "name"],
                name="unique_packaging_name_per_shop",
            ),
        ]
        ordering = ["name"]

    def __str__(self):
        return self.name


class Product(ShopScopedRecord):
    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        related_name="products",
    )

    class Unit(models.TextChoices):
        PIECE = "PIECE", "Piece"
        KILOGRAM = "KG", "Kilogram"
        GRAM = "G", "Gram"
        LITRE = "L", "Litre"
        MILLILITRE = "ML", "Millilitre"

    brand = models.ForeignKey(
        Brand,
        on_delete=models.PROTECT,
        related_name="products",
        null=True,
        blank=True,
    )
    product_type = models.ForeignKey(
        ProductType,
        on_delete=models.PROTECT,
        related_name="products",
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=200)
    description = models.TextField(null=True, blank=True)
    image_url = models.URLField(max_length=2048, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    # Legacy fields remain nullable for rows created before variant support.
    barcode = models.CharField(max_length=50, blank=True)
    sku = models.CharField(max_length=50, blank=True)
    category = models.CharField(max_length=100, blank=True)
    unit = models.CharField(max_length=10, choices=Unit.choices, default=Unit.PIECE)
    cost_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
        null=True,
        blank=True,
    )
    selling_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
        null=True,
        blank=True,
    )
    reorder_level = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        default=0,
        validators=[MinValueValidator(Decimal("0.00"))],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_product_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "barcode"],
                condition=~models.Q(barcode=""),
                name="unique_product_barcode_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "sku"],
                condition=~models.Q(sku=""),
                name="unique_product_sku_per_shop",
            ),
        ]
        ordering = ["name"]

    def __str__(self):
        return self.name


class ProductVariant(ShopScopedRecord):
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="variants",
    )
    sku = models.CharField(max_length=50, null=True, blank=True)
    size_milli_units = models.PositiveIntegerField(null=True, blank=True)
    size_unit = models.CharField(max_length=10, null=True, blank=True)
    packaging_type = models.ForeignKey(
        PackagingType,
        on_delete=models.PROTECT,
        related_name="variants",
        null=True,
        blank=True,
    )
    abv_basis_points = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(10000)],
    )
    subtype = models.CharField(max_length=120, null=True, blank=True)
    flavour = models.CharField(max_length=120, null=True, blank=True)
    age_statement = models.CharField(max_length=80, null=True, blank=True)
    country_of_origin = models.CharField(max_length=100, null=True, blank=True)
    region = models.CharField(max_length=100, null=True, blank=True)
    sweetness = models.CharField(max_length=80, null=True, blank=True)
    grape_variety = models.CharField(max_length=120, null=True, blank=True)
    attributes_json = models.JSONField(null=True, blank=True)
    selling_unit = models.CharField(max_length=20, default="PIECE")
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_variant_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "sku"],
                condition=~models.Q(sku__isnull=True) & ~models.Q(sku=""),
                name="unique_variant_sku_per_shop",
            ),
        ]


class ProductBarcode(ShopScopedRecord):
    product_variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.CASCADE,
        related_name="barcodes",
    )
    barcode = models.CharField(max_length=80)
    barcode_type = models.CharField(max_length=20, default="EAN")
    is_primary = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_barcode_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "barcode"],
                name="unique_barcode_per_shop",
            ),
        ]


class VariantPrice(ShopScopedRecord):
    product_variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.CASCADE,
        related_name="prices",
    )
    cost_price_cents = models.PositiveBigIntegerField()
    selling_price_cents = models.PositiveBigIntegerField()
    effective_from = models.DateTimeField()
    effective_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_price_client_per_shop",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(effective_until__isnull=True)
                    | models.Q(effective_until__gt=models.F("effective_from"))
                ),
                name="valid_variant_price_period",
            ),
        ]
        ordering = ["-effective_from"]


class ProductAdditionRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        related_name="product_addition_requests",
    )
    requested_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="product_addition_requests",
    )
    reviewed_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reviewed_product_addition_requests",
    )
    details = models.JSONField()
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]