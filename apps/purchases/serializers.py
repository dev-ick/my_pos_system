from django.db import IntegrityError, transaction
from rest_framework import serializers

from apps.accounts.sync import versioned_update_or_create
from apps.products.models import ProductVariant
from apps.staff.models import StaffProfile

from .models import Purchase, PurchaseItem, Supplier


class SupplierInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField(max_length=160)
    phone = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=20)
    email = serializers.EmailField(required=False, allow_null=True, allow_blank=True)
    address = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=255)
    notes = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    is_active = serializers.BooleanField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class PurchaseInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    supplier_id = serializers.UUIDField(required=False, allow_null=True)
    staff_id = serializers.UUIDField(required=False, allow_null=True)
    status = serializers.ChoiceField(choices=Purchase.Status.choices)
    invoice_reference = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=100)
    total_cents = serializers.IntegerField(min_value=0)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class PurchaseItemInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    purchase_id = serializers.UUIDField()
    product_variant_id = serializers.UUIDField()
    quantity_milli_units = serializers.IntegerField(min_value=1)
    purchase_price_cents = serializers.IntegerField(min_value=0)
    subtotal_cents = serializers.IntegerField(min_value=0)
    purchase_unit_name = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=80)
    purchase_quantity_milli_units = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    stock_units_per_purchase_unit_milli_units = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class PurchaseSyncSerializer(serializers.Serializer):
    suppliers = SupplierInputSerializer(many=True, required=False)
    purchases = PurchaseInputSerializer(many=True, required=False)
    items = PurchaseItemInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        counts = {"suppliers": 0, "purchases": 0, "items": 0}
        try:
            with transaction.atomic():
                for item in validated_data.get("suppliers", []):
                    values = dict(item)
                    client_id = values.pop("id")
                    versioned_update_or_create(
                        Supplier,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
                    counts["suppliers"] += 1

                for item in validated_data.get("purchases", []):
                    values = dict(item)
                    client_id = values.pop("id")
                    supplier_id = values.pop("supplier_id", None)
                    staff_id = values.pop("staff_id", None)
                    values["supplier"] = self._related(
                        Supplier,
                        shop,
                        supplier_id,
                        "supplier_id",
                    )
                    values["staff"] = self._related(
                        StaffProfile,
                        shop,
                        staff_id,
                        "staff_id",
                    )
                    versioned_update_or_create(
                        Purchase,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
                    counts["purchases"] += 1

                for item in validated_data.get("items", []):
                    values = dict(item)
                    client_id = values.pop("id")
                    purchase_id = values.pop("purchase_id")
                    variant_id = values.pop("product_variant_id")
                    values["purchase"] = self._related(
                        Purchase,
                        shop,
                        purchase_id,
                        "purchase_id",
                    )
                    values["product_variant"] = self._related(
                        ProductVariant,
                        shop,
                        variant_id,
                        "product_variant_id",
                    )
                    versioned_update_or_create(
                        PurchaseItem,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
                    counts["items"] += 1
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Purchase sync conflicts with a record in this shop."
            ) from error
        return counts

    @staticmethod
    def _related(model, shop, client_id, field_name):
        if client_id is None:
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


class SupplierOutputSerializer(SyncOutputSerializer):
    class Meta(SyncOutputSerializer.Meta):
        model = Supplier
        fields = SyncOutputSerializer.Meta.fields + [
            "name", "phone", "email", "address", "notes", "is_active"
        ]


class PurchaseOutputSerializer(SyncOutputSerializer):
    supplier_id = serializers.UUIDField(source="supplier.client_id", allow_null=True, read_only=True)
    staff_id = serializers.UUIDField(source="staff.client_id", allow_null=True, read_only=True)

    class Meta(SyncOutputSerializer.Meta):
        model = Purchase
        fields = SyncOutputSerializer.Meta.fields + [
            "supplier_id", "staff_id", "status", "invoice_reference", "total_cents"
        ]


class PurchaseItemOutputSerializer(SyncOutputSerializer):
    purchase_id = serializers.UUIDField(source="purchase.client_id", read_only=True)
    product_variant_id = serializers.UUIDField(source="product_variant.client_id", read_only=True)

    class Meta(SyncOutputSerializer.Meta):
        model = PurchaseItem
        fields = SyncOutputSerializer.Meta.fields + [
            "purchase_id",
            "product_variant_id",
            "quantity_milli_units",
            "purchase_price_cents",
            "subtotal_cents",
            "purchase_unit_name",
            "purchase_quantity_milli_units",
            "stock_units_per_purchase_unit_milli_units",
        ]