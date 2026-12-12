from django.db import models


class Promotion(models.Model):
    class DiscountType(models.TextChoices):
        PERCENT = "PERCENT", "Percent"
        FIXED = "FIXED", "Fixed amount"

    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField()
    name = models.CharField(max_length=160)
    discount_type = models.CharField(max_length=10, choices=DiscountType.choices)
    discount_value = models.PositiveBigIntegerField()
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_promotion_client_per_shop",
            ),
            models.CheckConstraint(
                condition=models.Q(discount_value__gt=0),
                name="promotion_discount_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(ends_at__isnull=True)
                    | models.Q(starts_at__isnull=True)
                    | models.Q(ends_at__gt=models.F("starts_at"))
                ),
                name="promotion_period_valid",
            ),
            ]


class PromotionVariant(models.Model):
    shop = models.ForeignKey("shops.Shop", on_delete=models.CASCADE)
    client_id = models.UUIDField()
    promotion = models.ForeignKey(
        Promotion,
        on_delete=models.CASCADE,
        related_name="variants",
    )
    product_variant = models.ForeignKey(
        "products.ProductVariant",
        on_delete=models.CASCADE,
        related_name="promotion_assignments",
    )
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "client_id"],
                name="unique_promotion_variant_client_per_shop",
            ),
            models.UniqueConstraint(
                fields=["shop", "promotion", "product_variant"],
                name="unique_variant_per_promotion_per_shop",
            ),
        ]