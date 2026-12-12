from django.db import IntegrityError, transaction
from rest_framework import serializers

from apps.accounts.sync import versioned_update_or_create
from apps.products.models import ProductVariant

from .models import Promotion, PromotionVariant


class PromotionInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField(max_length=160)
    discount_type = serializers.ChoiceField(choices=Promotion.DiscountType.choices)
    discount_value = serializers.IntegerField(min_value=1)
    starts_at = serializers.DateTimeField(required=False, allow_null=True)
    ends_at = serializers.DateTimeField(required=False, allow_null=True)
    is_active = serializers.BooleanField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs["discount_type"] == Promotion.DiscountType.PERCENT and attrs["discount_value"] > 10000:
            raise serializers.ValidationError(
                {"discount_value": "Percentage values are basis points and cannot exceed 100%."}
            )
        starts_at = attrs.get("starts_at")
        ends_at = attrs.get("ends_at")
        if starts_at is not None and ends_at is not None and ends_at <= starts_at:
            raise serializers.ValidationError(
                {"ends_at": "Promotion end must be after its start."}
            )
        return attrs


class PromotionVariantInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    promotion_id = serializers.UUIDField()
    product_variant_id = serializers.UUIDField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class PromotionSyncSerializer(serializers.Serializer):
    promotions = PromotionInputSerializer(many=True, required=False)
    variants = PromotionVariantInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        counts = {"promotions": 0, "variants": 0}
        try:
            with transaction.atomic():
                for item in validated_data.get("promotions", []):
                    values = dict(item)
                    client_id = values.pop("id")
                    versioned_update_or_create(
                        Promotion,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
                    counts["promotions"] += 1

                for item in validated_data.get("variants", []):
                    values = dict(item)
                    client_id = values.pop("id")
                    promotion_id = values.pop("promotion_id")
                    variant_id = values.pop("product_variant_id")
                    values["promotion"] = self._related(
                        Promotion,
                        shop,
                        promotion_id,
                        "promotion_id",
                    )
                    values["product_variant"] = self._related(
                        ProductVariant,
                        shop,
                        variant_id,
                        "product_variant_id",
                    )
                    versioned_update_or_create(
                        PromotionVariant,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
                    counts["variants"] += 1
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Promotion sync conflicts with a record in this shop."
            ) from error
        return counts

    @staticmethod
    def _related(model, shop, client_id, field_name):
        try:
            return model.objects.get(shop=shop, client_id=client_id)
        except model.DoesNotExist as error:
            raise serializers.ValidationError(
                {field_name: "The referenced record does not belong to this shop."}
            ) from error


class PromotionOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)

    class Meta:
        model = Promotion
        fields = [
            "id", "name", "discount_type", "discount_value", "starts_at",
            "ends_at", "is_active", "created_at", "updated_at", "deleted_at",
        ]


class PromotionVariantOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    promotion_id = serializers.UUIDField(source="promotion.client_id", read_only=True)
    product_variant_id = serializers.UUIDField(source="product_variant.client_id", read_only=True)

    class Meta:
        model = PromotionVariant
        fields = [
            "id", "promotion_id", "product_variant_id", "created_at",
            "updated_at", "deleted_at",
        ]