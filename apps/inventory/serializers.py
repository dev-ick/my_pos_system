from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone
import uuid
from rest_framework import serializers

from apps.accounts.sync import SyncConflict, versioned_update_or_create
from apps.products.models import ProductVariant
from apps.sales.models import Sale, SaleItem, SalesReturnItem

from .models import RestockRequest, StockMovement, VariantInventory


class InventoryBalanceInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product_variant_id = serializers.UUIDField()
    quantity_milli_units = serializers.IntegerField(min_value=0)
    reorder_level_milli_units = serializers.IntegerField(min_value=0)
    created_at = serializers.DateTimeField(required=False)
    updated_at = serializers.DateTimeField(required=False)
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class StockMovementInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    product_variant_id = serializers.UUIDField()
    sale_id = serializers.UUIDField(required=False, allow_null=True)
    sale_item_id = serializers.UUIDField(required=False, allow_null=True)
    purchase_id = serializers.UUIDField(required=False, allow_null=True)
    staff_id = serializers.UUIDField(required=False, allow_null=True)
    transaction_type = serializers.ChoiceField(choices=StockMovement.TransactionType.choices)
    quantity_milli_units = serializers.IntegerField(min_value=1)
    quantity_before_milli_units = serializers.IntegerField(min_value=0)
    quantity_after_milli_units = serializers.IntegerField(min_value=0)
    reference = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    note = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class RestockRequestCreateSerializer(serializers.Serializer):
    product_variant_id = serializers.UUIDField()
    quantity_milli_units = serializers.IntegerField(
        min_value=1,
        max_value=999999999999,
    )
    note = serializers.CharField(max_length=500, required=False, allow_blank=True)

    def validate_product_variant_id(self, value):
        shop = self.context["shop"]
        variant = ProductVariant.objects.filter(
            shop=shop,
            client_id=value,
            is_active=True,
            deleted_at__isnull=True,
            product__is_active=True,
            product__deleted_at__isnull=True,
        ).first()
        if variant is None:
            raise serializers.ValidationError(
                "Choose an active product in your shop."
            )
        self.context["variant"] = variant
        return value

    def create(self, validated_data):
        request = self.context["request"]
        return RestockRequest.objects.create(
            shop=self.context["shop"],
            product_variant=self.context["variant"],
            requested_by=request.user,
            quantity_milli_units=validated_data["quantity_milli_units"],
            note=validated_data.get("note", "").strip(),
        )


class RestockRequestBatchCreateSerializer(serializers.Serializer):
    items = RestockRequestCreateSerializer(many=True, allow_empty=False)
    batch_id = serializers.UUIDField(required=False)

    def validate_items(self, items):
        variant_ids = [item["product_variant_id"] for item in items]
        if len(variant_ids) != len(set(variant_ids)):
            raise serializers.ValidationError(
                "A product can only appear once in a restock request batch."
            )
        return items

    def create(self, validated_data):
        request = self.context["request"]
        batch_id = validated_data.get("batch_id") or uuid.uuid4()
        requests = [
            RestockRequest.objects.create(
                shop=self.context["shop"],
                product_variant=ProductVariant.objects.get(
                    shop=self.context["shop"],
                    client_id=item["product_variant_id"],
                ),
                requested_by=request.user,
                batch_id=batch_id,
                quantity_milli_units=item["quantity_milli_units"],
                note=item.get("note", "").strip(),
            )
            for item in validated_data["items"]
        ]
        return batch_id, requests


class RestockRequestOutputSerializer(serializers.ModelSerializer):
    product_variant_id = serializers.UUIDField(
        source="product_variant.client_id",
        read_only=True,
    )
    product_name = serializers.CharField(
        source="product_variant.product.name",
        read_only=True,
    )
    variant_name = serializers.SerializerMethodField()
    requester_name = serializers.CharField(
        source="requested_by.get_full_name",
        read_only=True,
    )
    requester_email = serializers.EmailField(
        source="requested_by.email",
        read_only=True,
    )
    order_purchase_id = serializers.SerializerMethodField()
    order_item_id = serializers.SerializerMethodField()

    class Meta:
        model = RestockRequest
        fields = [
            "id",
            "batch_id",
            "product_variant_id",
            "product_name",
            "variant_name",
            "quantity_milli_units",
            "note",
            "status",
            "order_purchase_id",
            "order_item_id",
            "requester_name",
            "requester_email",
            "created_at",
            "reviewed_at",
        ]
        read_only_fields = fields

    def get_variant_name(self, instance):
        variant = instance.product_variant
        if variant.size_milli_units:
            return f"{variant.size_milli_units / 1000:g} {variant.size_unit or 'ML'}"
        return variant.sku or "Variant"

    def get_order_purchase_id(self, instance):
        if instance.order_purchase_id is None:
            return None
        return str(instance.order_purchase.client_id)

    def get_order_item_id(self, instance):
        if instance.order_item_id is None:
            return None
        return str(instance.order_item.client_id)


class InventorySyncSerializer(serializers.Serializer):
    balances = InventoryBalanceInputSerializer(many=True, required=False)
    movements = StockMovementInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        actor = self.context["request"].user
        counts = {"balances": 0, "movements": 0}
        try:
            with transaction.atomic():
                balances = validated_data.get("balances", [])
                movements = validated_data.get("movements", [])
                if actor.role == "CASHIER":
                    self._apply_cashier_inventory(shop, balances, movements)
                    counts["balances"] = len(balances)

                for item in balances if actor.role != "CASHIER" else []:
                    values = dict(item)
                    client_id = values.pop("id")
                    variant_id = values.pop("product_variant_id")
                    values["product_variant"] = self._variant(shop, variant_id)
                    updated_at = values.get("updated_at")
                    versioned_update_or_create(
                        VariantInventory,
                        shop=shop,
                        client_id=client_id,
                        lookup={"product_variant": values["product_variant"]},
                        defaults=values,
                        create_defaults={"client_id": client_id},
                        updated_at=updated_at,
                    )
                    counts["balances"] += 1

                for item in movements:
                    values = dict(item)
                    client_id = values.pop("id")
                    variant_id = values.pop("product_variant_id")
                    values["product_variant"] = self._variant(shop, variant_id)
                    values["sale_client_id"] = values.pop("sale_id", None)
                    values["sale_item_client_id"] = values.pop("sale_item_id", None)
                    values["purchase_client_id"] = values.pop("purchase_id", None)
                    values["staff_client_id"] = values.pop("staff_id", None)
                    movement, created = StockMovement.objects.get_or_create(
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                    )
                    if not created and not self._matches(movement, values):
                        raise serializers.ValidationError(
                            {"movements": "A movement ID was replayed with different data."}
                        )
                    counts["movements"] += 1
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Inventory sync conflicts with an existing record in this shop."
            ) from error
        return counts

    def _apply_cashier_inventory(self, shop, balances, movements):
        changes = {}
        movement_variants = set()
        sale_movement_quantities = {}
        return_movement_quantities = {}
        seen_movement_ids = set()
        new_movement_count = 0
        for item in movements:
            if item["id"] in seen_movement_ids:
                raise serializers.ValidationError(
                    {"movements": "A movement ID can appear only once per sync batch."}
                )
            seen_movement_ids.add(item["id"])
            movement_type = item["transaction_type"]
            if movement_type not in {
                StockMovement.TransactionType.SALE,
                StockMovement.TransactionType.SALE_RETURN,
            }:
                raise serializers.ValidationError(
                    {"movements": "Cashiers can sync sales and sale returns only."}
                )
            if movement_type == StockMovement.TransactionType.SALE and not item.get(
                "sale_id"
            ):
                raise serializers.ValidationError(
                    {"movements": "A sale stock movement must reference a sale."}
                )
            if (
                movement_type == StockMovement.TransactionType.SALE
                and not item.get("sale_item_id")
            ):
                raise serializers.ValidationError(
                    {"movements": "A sale stock movement must reference its sale item."}
                )
            if (
                movement_type == StockMovement.TransactionType.SALE_RETURN
                and not item.get("sale_id")
            ):
                raise serializers.ValidationError(
                    {"movements": "A return stock movement must reference a sale."}
                )
            if (
                movement_type == StockMovement.TransactionType.SALE_RETURN
                and (not item.get("sale_item_id") or not item.get("reference"))
            ):
                raise serializers.ValidationError(
                    {
                        "movements": (
                            "A return stock movement must reference its return "
                            "and sale item."
                        )
                    }
                )
            variant = self._variant(shop, item["product_variant_id"])
            movement_variants.add(str(variant.client_id))
            existing = StockMovement.objects.filter(
                shop=shop,
                client_id=item["id"],
            ).first()
            if existing is not None:
                if not self._matches(existing, self._movement_values(item, variant)):
                    raise serializers.ValidationError(
                        {"movements": "A movement ID was replayed with different data."}
                    )
                continue
            new_movement_count += 1
            delta = item["quantity_milli_units"]
            if movement_type == StockMovement.TransactionType.SALE:
                delta = -delta
                sale_key = (
                    str(item["sale_id"]),
                    str(item["sale_item_id"]),
                    variant.pk,
                )
                sale_movement_quantities[sale_key] = (
                    sale_movement_quantities.get(sale_key, 0)
                    + item["quantity_milli_units"]
                )
            elif movement_type == StockMovement.TransactionType.SALE_RETURN:
                return_key = (
                    str(item["sale_id"]),
                    str(item["sale_item_id"]),
                    item["reference"],
                    variant.pk,
                )
                return_movement_quantities[return_key] = (
                    return_movement_quantities.get(return_key, 0)
                    + item["quantity_milli_units"]
                )
            changes[variant.pk] = changes.get(variant.pk, 0) + delta

        if movements and new_movement_count == 0:
            return

        for (sale_id, sale_item_id, variant_id), quantity in (
            sale_movement_quantities.items()
        ):
            sale_item = SaleItem.objects.filter(
                shop=shop,
                sale__shop=shop,
                sale__client_id=sale_id,
                sale__status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
                sale__deleted_at__isnull=True,
                client_id=sale_item_id,
                deleted_at__isnull=True,
            ).select_related("product_variant").first()
            if sale_item is None or sale_item.product_variant is None:
                raise serializers.ValidationError(
                    {"movements": "The sale movement does not match an authorized sale item."}
                )
            target, authorized_quantity = self._sale_stock_target(
                sale_item,
                sale_item.quantity_milli_units,
            )
            if target.pk != variant_id:
                raise serializers.ValidationError(
                    {"movements": "The sale movement targets the wrong inventory source."}
                )
            already_sold = StockMovement.objects.filter(
                shop=shop,
                sale_client_id=sale_id,
                sale_item_client_id=sale_item_id,
                product_variant_id=variant_id,
                transaction_type=StockMovement.TransactionType.SALE,
            ).aggregate(total=Sum("quantity_milli_units"))["total"] or 0
            if already_sold + quantity > authorized_quantity:
                raise serializers.ValidationError(
                    {
                        "movements": (
                            "The sale movement does not match an authorized "
                            "sale item."
                        )
                    }
                )

        for (sale_id, sale_item_id, return_id, variant_id), quantity in (
            return_movement_quantities.items()
        ):
            return_items = SalesReturnItem.objects.filter(
                shop=shop,
                return_record__shop=shop,
                return_record__client_id=return_id,
                return_record__sale__shop=shop,
                return_record__sale__client_id=sale_id,
                return_record__deleted_at__isnull=True,
                sale_item__shop=shop,
                sale_item__client_id=sale_item_id,
                sale_item__sale__client_id=sale_id,
                sale_item__deleted_at__isnull=True,
                restocked=True,
                deleted_at__isnull=True,
            ).select_related("sale_item__product_variant")
            authorized_quantity = 0
            for return_item in return_items:
                if return_item.sale_item.product_variant is None:
                    continue
                target, stock_quantity = self._sale_stock_target(
                    return_item.sale_item,
                    return_item.quantity_milli_units,
                )
                if target.pk == variant_id:
                    authorized_quantity += stock_quantity
            already_restocked = StockMovement.objects.filter(
                shop=shop,
                sale_client_id=sale_id,
                sale_item_client_id=sale_item_id,
                reference=return_id,
                product_variant_id=variant_id,
                transaction_type=StockMovement.TransactionType.SALE_RETURN,
            ).aggregate(total=Sum("quantity_milli_units"))["total"] or 0
            if (
                not authorized_quantity
                or already_restocked + quantity > authorized_quantity
            ):
                raise serializers.ValidationError(
                    {
                        "movements": (
                            "The return movement does not match an authorized "
                            "restocked sale item."
                        )
                    }
                )

        balance_variants = {
            str(item["product_variant_id"]) for item in balances
        }
        if balance_variants != movement_variants:
            raise serializers.ValidationError(
                {"balances": "Cashier stock updates must match new sale movements."}
            )

        for item in balances:
            variant = self._variant(shop, item["product_variant_id"])
            inventory = VariantInventory.objects.select_for_update().filter(
                shop=shop,
                product_variant=variant,
            ).first()
            if inventory is None:
                raise SyncConflict(
                    {"inventory": "Shop inventory changed; refresh and retry."}
                )
            expected = inventory.quantity_milli_units + changes.get(variant.pk, 0)
            if expected < 0:
                raise serializers.ValidationError(
                    {"quantity_milli_units": "The shop no longer has enough stock."}
                )
            if item["quantity_milli_units"] != expected:
                raise SyncConflict(
                    {"inventory": "Stock changed on another device; retry the sale."}
                )
            if changes.get(variant.pk, 0) != 0:
                inventory.quantity_milli_units = expected
                inventory.updated_at = timezone.now()
                inventory.save(
                    update_fields=["quantity_milli_units", "updated_at"]
                )

    @staticmethod
    def _sale_stock_target(sale_item, quantity_milli_units):
        variant = sale_item.product_variant
        attributes = variant.attributes_json or {}
        if not isinstance(attributes, dict):
            raise serializers.ValidationError(
                {"movements": "The sale item has invalid inventory configuration."}
            )
        sales_type = attributes.get("sales_type", "PACKAGED")
        if sales_type not in {"PACKAGED", "MEASURED_POUR", "COCKTAIL"}:
            raise serializers.ValidationError(
                {"movements": "The sale item has an unsupported sales type."}
            )
        if sales_type != "MEASURED_POUR":
            return variant, quantity_milli_units

        source_id = attributes.get("stock_source_variant_id")
        serving_volume = attributes.get("serving_volume_milli_units")
        if (
            not isinstance(source_id, str)
            or type(serving_volume) is not int
            or serving_volume <= 0
        ):
            raise serializers.ValidationError(
                {"movements": "The measured pour has invalid inventory configuration."}
            )
        try:
            source_uuid = uuid.UUID(source_id)
        except ValueError as error:
            raise serializers.ValidationError(
                {"movements": "The measured pour has invalid inventory configuration."}
            ) from error
        source = ProductVariant.objects.filter(
            shop=sale_item.shop,
            client_id=source_uuid,
            is_active=True,
            deleted_at__isnull=True,
            product__is_active=True,
            product__deleted_at__isnull=True,
        ).first()
        source_attributes = (
            source.attributes_json if source is not None else None
        )
        if source is None or not source.size_milli_units:
            raise serializers.ValidationError(
                {"movements": "The measured pour inventory source is invalid."}
            )
        if source_attributes is not None and not isinstance(source_attributes, dict):
            raise serializers.ValidationError(
                {"movements": "The measured pour inventory source is invalid."}
            )
        if (
            (source_attributes or {}).get("sales_type", "PACKAGED") != "PACKAGED"
            or serving_volume > source.size_milli_units
        ):
            raise serializers.ValidationError(
                {"movements": "The measured pour inventory source is invalid."}
            )
        consumed = quantity_milli_units * serving_volume
        stock_quantity = (
            consumed + source.size_milli_units - 1
        ) // source.size_milli_units
        return source, stock_quantity

    @staticmethod
    def _movement_values(item, variant):
        return {
            "product_variant": variant,
            "sale_client_id": item.get("sale_id"),
            "sale_item_client_id": item.get("sale_item_id"),
            "purchase_client_id": item.get("purchase_id"),
            "staff_client_id": item.get("staff_id"),
            "transaction_type": item["transaction_type"],
            "quantity_milli_units": item["quantity_milli_units"],
            "quantity_before_milli_units": item["quantity_before_milli_units"],
            "quantity_after_milli_units": item["quantity_after_milli_units"],
            "reference": item.get("reference"),
            "note": item.get("note"),
            "created_at": item["created_at"],
            "updated_at": item["updated_at"],
            "deleted_at": item.get("deleted_at"),
        }

    @staticmethod
    def _variant(shop, client_id):
        try:
            return ProductVariant.objects.get(shop=shop, client_id=client_id)
        except ProductVariant.DoesNotExist as error:
            raise serializers.ValidationError(
                {"product_variant_id": "The variant does not belong to this shop."}
            ) from error

    @staticmethod
    def _matches(movement, values):
        return all(
            getattr(movement, field) == value
            for field, value in values.items()
        )


class InventoryOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    product_variant_id = serializers.UUIDField(
        source="product_variant.client_id",
        read_only=True,
    )

    class Meta:
        model = VariantInventory
        fields = [
            "id",
            "product_variant_id",
            "quantity_milli_units",
            "reorder_level_milli_units",
            "created_at",
            "updated_at",
            "deleted_at",
        ]


class StockMovementOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    product_variant_id = serializers.UUIDField(
        source="product_variant.client_id",
        read_only=True,
    )
    sale_id = serializers.UUIDField(source="sale_client_id", allow_null=True, read_only=True)
    sale_item_id = serializers.UUIDField(
        source="sale_item_client_id",
        allow_null=True,
        read_only=True,
    )
    purchase_id = serializers.UUIDField(
        source="purchase_client_id",
        allow_null=True,
        read_only=True,
    )
    staff_id = serializers.UUIDField(source="staff_client_id", allow_null=True, read_only=True)

    class Meta:
        model = StockMovement
        fields = [
            "id",
            "product_variant_id",
            "sale_id",
            "sale_item_id",
            "purchase_id",
            "staff_id",
            "transaction_type",
            "quantity_milli_units",
            "quantity_before_milli_units",
            "quantity_after_milli_units",
            "reference",
            "note",
            "created_at",
            "updated_at",
            "deleted_at",
        ]