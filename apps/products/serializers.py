from django.db import IntegrityError, transaction
from rest_framework import serializers

from apps.accounts.sync import versioned_update_or_create

from .models import (
    Brand,
    PackagingType,
    Product,
    ProductBarcode,
    ProductAdditionRequest,
    ProductType,
    ProductVariant,
    VariantPrice,
)


class ProductAdditionRequestDetailsSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=200)
    barcodes = serializers.ListField(
        child=serializers.CharField(max_length=80),
        required=False,
        default=list,
        max_length=20,
    )
    sku = serializers.CharField(max_length=50, allow_blank=True, required=False)
    product_type = serializers.CharField(max_length=80)
    brand = serializers.CharField(max_length=120, allow_blank=True, required=False)
    subtype = serializers.CharField(max_length=120, allow_blank=True, required=False)
    size_milli_units = serializers.IntegerField(
        min_value=1,
        max_value=2147483647,
        allow_null=True,
        required=False,
    )
    packaging_type = serializers.CharField(
        max_length=80,
        allow_blank=True,
        required=False,
    )
    abv_basis_points = serializers.IntegerField(
        min_value=0,
        max_value=10000,
        allow_null=True,
        required=False,
    )
    flavour = serializers.CharField(max_length=120, allow_blank=True, required=False)
    age_statement = serializers.CharField(max_length=80, allow_blank=True, required=False)
    country_of_origin = serializers.CharField(max_length=100, allow_blank=True, required=False)
    region = serializers.CharField(max_length=100, allow_blank=True, required=False)
    sweetness = serializers.CharField(max_length=80, allow_blank=True, required=False)
    grape_variety = serializers.CharField(max_length=120, allow_blank=True, required=False)
    selling_unit = serializers.ChoiceField(
        choices=["PIECE", "KG", "G", "L", "ML"],
        default="PIECE",
    )


class ProductAdditionRequestCreateSerializer(serializers.Serializer):
    details = ProductAdditionRequestDetailsSerializer()

    def create(self, validated_data):
        request = self.context["request"]
        return ProductAdditionRequest.objects.create(
            shop=request.user.shop,
            requested_by=request.user,
            details=validated_data["details"],
        )


class ProductAdditionRequestOutputSerializer(serializers.ModelSerializer):
    requester_name = serializers.CharField(
        source="requested_by.get_full_name",
        read_only=True,
    )
    requester_email = serializers.EmailField(
        source="requested_by.email",
        read_only=True,
    )

    class Meta:
        model = ProductAdditionRequest
        fields = [
            "id",
            "details",
            "status",
            "requester_name",
            "requester_email",
            "created_at",
            "reviewed_at",
        ]
        read_only_fields = fields


class ProductAdditionRequestReviewSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=["approve", "reject"])
    sales_type = serializers.ChoiceField(
        choices=["PACKAGED", "MEASURED_POUR", "COCKTAIL"],
        required=False,
    )
    size_milli_units = serializers.IntegerField(
        min_value=1,
        max_value=2147483647,
        required=False,
    )
    stock_source_variant_id = serializers.UUIDField(required=False, allow_null=True)
    cost_price_cents = serializers.IntegerField(min_value=0, required=False)
    selling_price_cents = serializers.IntegerField(min_value=1, required=False)
    opening_stock_milli_units = serializers.IntegerField(min_value=0, required=False)
    reorder_level_milli_units = serializers.IntegerField(min_value=0, required=False)

    def validate(self, attrs):
        if attrs["action"] == "approve":
            required = (
                "sales_type",
                "cost_price_cents",
                "selling_price_cents",
                "opening_stock_milli_units",
            )
            missing = [field for field in required if field not in attrs]
            if attrs.get("sales_type") in {"PACKAGED", "MEASURED_POUR"}:
                if "size_milli_units" not in attrs:
                    missing.append("size_milli_units")
            if (
                attrs.get("sales_type") == "MEASURED_POUR"
                and not attrs.get("stock_source_variant_id")
            ):
                missing.append("stock_source_variant_id")
            if missing:
                raise serializers.ValidationError(
                    {field: "This field is required for approval." for field in missing}
                )
            if (
                attrs.get("sales_type") != "MEASURED_POUR"
                and attrs.get("stock_source_variant_id") is not None
            ):
                raise serializers.ValidationError(
                    {"stock_source_variant_id": "Only measured pours use a stock source."}
                )
            if (
                attrs.get("sales_type") == "MEASURED_POUR"
                and attrs.get("opening_stock_milli_units") != 0
            ):
                raise serializers.ValidationError(
                    {"opening_stock_milli_units": "Measured pours do not have independent stock."}
                )
        return attrs


class BrandSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    name = serializers.CharField(max_length=120)
    description = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    image_url = serializers.URLField(required=False, allow_null=True, allow_blank=True)
    is_active = serializers.BooleanField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class ProductTypeSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    name = serializers.CharField(max_length=80)
    description = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    parent_id = serializers.UUIDField(required=False, allow_null=True)
    is_active = serializers.BooleanField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class PackagingTypeSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    name = serializers.CharField(max_length=80)
    is_active = serializers.BooleanField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class ProductSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    brand_id = serializers.UUIDField(required=False, allow_null=True)
    product_type_id = serializers.UUIDField(required=False, allow_null=True)
    name = serializers.CharField(max_length=200)
    description = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    image_url = serializers.URLField(
        max_length=2048,
        required=False,
        allow_null=True,
        allow_blank=True,
    )
    is_active = serializers.BooleanField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class ProductVariantSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    product_id = serializers.UUIDField()
    packaging_type_id = serializers.UUIDField(required=False, allow_null=True)
    sku = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    size_milli_units = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    size_unit = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=10)
    abv_basis_points = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=10000)
    subtype = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=120)
    flavour = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=120)
    age_statement = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=80)
    country_of_origin = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=100)
    region = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=100)
    sweetness = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=80)
    grape_variety = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=120)
    attributes_json = serializers.JSONField(required=False, allow_null=True)
    selling_unit = serializers.CharField(required=False, max_length=20)
    is_active = serializers.BooleanField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class ProductBarcodeSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    product_variant_id = serializers.UUIDField()
    barcode = serializers.CharField(max_length=80)
    barcode_type = serializers.CharField(required=False, max_length=20)
    is_primary = serializers.BooleanField()
    is_active = serializers.BooleanField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class VariantPriceSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    product_variant_id = serializers.UUIDField()
    cost_price_cents = serializers.IntegerField(min_value=0)
    selling_price_cents = serializers.IntegerField(min_value=0)
    effective_from = serializers.DateTimeField()
    effective_until = serializers.DateTimeField(required=False, allow_null=True)
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class CatalogSyncSerializer(serializers.Serializer):
    brands = BrandSyncInputSerializer(many=True, required=False)
    product_types = ProductTypeSyncInputSerializer(many=True, required=False)
    packaging_types = PackagingTypeSyncInputSerializer(many=True, required=False)
    products = ProductSyncInputSerializer(many=True, required=False)
    variants = ProductVariantSyncInputSerializer(many=True, required=False)
    barcodes = ProductBarcodeSyncInputSerializer(many=True, required=False)
    prices = VariantPriceSyncInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        counts = {}
        try:
            with transaction.atomic():
                for key, model in (
                    ("brands", Brand),
                    ("packaging_types", PackagingType),
                ):
                    items = validated_data.get(key, [])
                    for item in items:
                        values = dict(item)
                        client_id = values.pop("id")
                        versioned_update_or_create(
                            model,
                            shop=shop,
                            client_id=client_id,
                            defaults=values,
                            updated_at=values.get("updated_at"),
                        )
                    counts[key] = len(items)

                product_types = validated_data.get("product_types", [])
                product_type_aliases = self._upsert_product_types(
                    shop,
                    product_types,
                )
                counts["product_types"] = len(product_types)

                products = validated_data.get("products", [])
                for item in products:
                    values = dict(item)
                    client_id = values.pop("id")
                    brand_id = values.pop("brand_id", None)
                    product_type_id = values.pop("product_type_id", None)
                    values["brand"] = self._related(
                        Brand,
                        shop,
                        brand_id,
                        "brand_id",
                        allow_null=True,
                    )
                    values["product_type"] = product_type_aliases.get(
                        product_type_id
                    ) or self._related(
                        ProductType, shop, product_type_id, "product_type_id",
                        allow_null=True,
                    )
                    versioned_update_or_create(
                        Product,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
                counts["products"] = len(products)

                variants = validated_data.get("variants", [])
                for item in variants:
                    values = dict(item)
                    client_id = values.pop("id")
                    product_id = values.pop("product_id")
                    packaging_type_id = values.pop("packaging_type_id", None)
                    values["product"] = self._related(
                        Product,
                        shop,
                        product_id,
                        "product_id",
                    )
                    values["packaging_type"] = self._related(
                        PackagingType,
                        shop,
                        packaging_type_id,
                        "packaging_type_id",
                        allow_null=True,
                    )
                    versioned_update_or_create(
                        ProductVariant,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
                counts["variants"] = len(variants)

                for key, model in (
                    ("barcodes", ProductBarcode),
                    ("prices", VariantPrice),
                ):
                    items = validated_data.get(key, [])
                    for item in items:
                        values = dict(item)
                        client_id = values.pop("id")
                        variant_id = values.pop("product_variant_id")
                        values["product_variant"] = self._related(
                            ProductVariant,
                            shop,
                            variant_id,
                            "product_variant_id",
                        )
                        versioned_update_or_create(
                            model,
                            shop=shop,
                            client_id=client_id,
                            defaults=values,
                            updated_at=values.get("updated_at"),
                        )
                    counts[key] = len(items)
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Catalog sync conflicts with an existing record in this shop."
            ) from error
        return counts

    def _upsert_product_types(self, shop, items):
        pending = list(items)
        pending_ids = {item["id"] for item in pending}
        processed_ids = set()
        resolved_types = {}
        while pending:
            remaining = []
            progressed = False
            for item in pending:
                values = dict(item)
                client_id = values.pop("id")
                parent_id = values.pop("parent_id", None)
                if parent_id in pending_ids and parent_id not in processed_ids:
                    remaining.append(item)
                    continue
                parent = resolved_types.get(parent_id)
                if parent is None:
                    parent = self._related(
                        ProductType,
                        shop,
                        parent_id,
                        "parent_id",
                        allow_null=True,
                    )
                ancestor = parent
                seen_ancestors = set()
                while ancestor is not None:
                    if ancestor.client_id == client_id or ancestor.pk in seen_ancestors:
                        raise serializers.ValidationError(
                            {"product_types": "Category hierarchy cannot contain cycles."}
                        )
                    seen_ancestors.add(ancestor.pk)
                    ancestor = ancestor.parent
                values["parent"] = parent
                existing_type = ProductType.objects.filter(
                    shop=shop,
                    parent=parent,
                    name=values["name"],
                ).first()
                if (
                    existing_type is not None
                    and existing_type.client_id != client_id
                ):
                    resolved_types[client_id] = existing_type
                    processed_ids.add(client_id)
                    progressed = True
                    continue
                product_type, _ = versioned_update_or_create(
                    ProductType,
                    shop=shop,
                    client_id=client_id,
                    defaults=values,
                    updated_at=values.get("updated_at"),
                )
                resolved_types[client_id] = product_type
                processed_ids.add(client_id)
                progressed = True
            if not progressed:
                raise serializers.ValidationError(
                    {"product_types": "Category parents must exist and cannot contain cycles."}
                )
            pending = remaining
        return resolved_types

    def _related(self, model, shop, client_id, field_name, allow_null=False):
        if client_id is None and allow_null:
            return None
        try:
            return model.objects.get(shop=shop, client_id=client_id)
        except model.DoesNotExist as error:
            raise serializers.ValidationError(
                {field_name: "The referenced record does not belong to this shop."}
            ) from error


class SyncOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)

    class Meta:
        fields = ["id", "created_at", "updated_at", "deleted_at"]


class BrandOutputSerializer(SyncOutputSerializer):
    class Meta(SyncOutputSerializer.Meta):
        model = Brand
        fields = SyncOutputSerializer.Meta.fields + [
            "name",
            "description",
            "image_url",
            "is_active",
        ]


class ProductTypeOutputSerializer(SyncOutputSerializer):
    parent_id = serializers.UUIDField(
        source="parent.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta(SyncOutputSerializer.Meta):
        model = ProductType
        fields = SyncOutputSerializer.Meta.fields + [
            "name",
            "description",
            "parent_id",
            "is_active",
        ]


class PackagingTypeOutputSerializer(SyncOutputSerializer):
    class Meta(SyncOutputSerializer.Meta):
        model = PackagingType
        fields = SyncOutputSerializer.Meta.fields + ["name", "is_active"]


class ProductOutputSerializer(SyncOutputSerializer):
    brand_id = serializers.UUIDField(source="brand.client_id", allow_null=True, read_only=True)
    product_type_id = serializers.UUIDField(
        source="product_type.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta(SyncOutputSerializer.Meta):
        model = Product
        fields = SyncOutputSerializer.Meta.fields + [
            "brand_id",
            "product_type_id",
            "name",
            "description",
            "image_url",
            "is_active",
        ]


class ProductVariantOutputSerializer(SyncOutputSerializer):
    product_id = serializers.UUIDField(source="product.client_id", read_only=True)
    packaging_type_id = serializers.UUIDField(
        source="packaging_type.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta(SyncOutputSerializer.Meta):
        model = ProductVariant
        fields = SyncOutputSerializer.Meta.fields + [
            "product_id",
            "packaging_type_id",
            "sku",
            "size_milli_units",
            "size_unit",
            "abv_basis_points",
            "subtype",
            "flavour",
            "age_statement",
            "country_of_origin",
            "region",
            "sweetness",
            "grape_variety",
            "attributes_json",
            "selling_unit",
            "is_active",
        ]


class ProductBarcodeOutputSerializer(SyncOutputSerializer):
    product_variant_id = serializers.UUIDField(
        source="product_variant.client_id",
        read_only=True,
    )

    class Meta(SyncOutputSerializer.Meta):
        model = ProductBarcode
        fields = SyncOutputSerializer.Meta.fields + [
            "product_variant_id",
            "barcode",
            "barcode_type",
            "is_primary",
            "is_active",
        ]


class VariantPriceOutputSerializer(SyncOutputSerializer):
    product_variant_id = serializers.UUIDField(
        source="product_variant.client_id",
        read_only=True,
    )

    class Meta(SyncOutputSerializer.Meta):
        model = VariantPrice
        fields = SyncOutputSerializer.Meta.fields + [
            "product_variant_id",
            "cost_price_cents",
            "selling_price_cents",
            "effective_from",
            "effective_until",
        ]