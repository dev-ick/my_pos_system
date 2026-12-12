from django.db import IntegrityError, transaction
from django.db.models import Sum
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.accounts.sync import SyncConflict, versioned_update_or_create
from apps.cash_management.models import CashSession
from apps.payments.models import Payment
from apps.products.models import ProductVariant
from apps.shops.models import Shop
from apps.staff.models import StaffProfile

from .models import Sale, SaleItem, SalesReturn, SalesReturnItem
from .receipts import issue_receipt_number


class SaleInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    staff_id = serializers.UUIDField(required=False, allow_null=True)
    subtotal_cents = serializers.IntegerField(min_value=0)
    discount_cents = serializers.IntegerField(min_value=0)
    total_cents = serializers.IntegerField(min_value=0)
    status = serializers.ChoiceField(choices=Sale.Status.choices)
    payment_status = serializers.ChoiceField(choices=Sale.PaymentStatus.choices)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class SaleItemInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    sale_id = serializers.UUIDField()
    product_variant_id = serializers.UUIDField(required=False, allow_null=True)
    product_name_snapshot = serializers.CharField(max_length=200)
    variant_name_snapshot = serializers.CharField(max_length=200)
    sku_snapshot = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=100)
    barcode_snapshot = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=100)
    quantity_milli_units = serializers.IntegerField(min_value=1)
    unit_price_cents = serializers.IntegerField(min_value=0)
    unit_cost_cents = serializers.IntegerField(
        min_value=0,
        required=False,
        allow_null=True,
    )
    discount_cents = serializers.IntegerField(min_value=0)
    subtotal_cents = serializers.IntegerField(min_value=0)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class SalesSyncSerializer(serializers.Serializer):
    sales = SaleInputSerializer(many=True, required=False)
    items = SaleItemInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        sales = validated_data.get("sales", [])
        items = validated_data.get("items", [])
        try:
            with transaction.atomic():
                receipt_shop = (
                    Shop.objects.select_for_update().get(pk=shop.pk)
                    if sales
                    else shop
                )
                for item in sales:
                    values = dict(item)
                    client_id = values.pop("id")
                    staff_id = values.pop("staff_id", None)
                    values["staff"] = self._staff(shop, staff_id)
                    existing = Sale.objects.select_for_update().filter(
                        shop=shop,
                        client_id=client_id,
                    ).first()
                    finalized_statuses = {
                        Sale.Status.COMPLETED,
                        Sale.Status.CANCELLED,
                        Sale.Status.REFUNDED,
                    }
                    if (
                        values.get("deleted_at") is not None
                        and values["status"] in finalized_statuses
                        and (
                            existing is None
                            or existing.status not in finalized_statuses
                            or existing.deleted_at != values["deleted_at"]
                        )
                    ):
                        raise SyncConflict(
                            {"sales": "Finalized sales cannot be deleted through sync."}
                        )
                    if existing is not None:
                        immutable_fields = (
                            "staff",
                            "subtotal_cents",
                            "discount_cents",
                            "total_cents",
                            "created_at",
                        )
                        if any(
                            getattr(existing, field) != values[field]
                            for field in immutable_fields
                        ):
                            raise SyncConflict(
                                {"sales": "A recorded sale's financial snapshot cannot be changed."}
                            )
                        if existing.status in finalized_statuses and (
                            values["status"] != existing.status
                            or values["payment_status"] != existing.payment_status
                        ):
                            raise SyncConflict(
                                {"sales": "The server has finalized this sale; refresh its status."}
                            )
                    create_defaults = (
                        {
                            **values,
                            "receipt_number": issue_receipt_number(receipt_shop),
                        }
                        if existing is None
                        else None
                    )
                    versioned_update_or_create(
                        Sale,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                        create_defaults=create_defaults,
                    )

                for item in items:
                    values = dict(item)
                    client_id = values.pop("id")
                    sale_id = values.pop("sale_id")
                    variant_id = values.pop("product_variant_id", None)
                    values["sale"] = self._sale(shop, sale_id)
                    values["product_variant"] = self._variant(shop, variant_id)
                    existing = SaleItem.objects.select_for_update().filter(
                        shop=shop,
                        client_id=client_id,
                    ).first()
                    if existing is not None and any(
                        getattr(existing, field) != value
                        for field, value in values.items()
                        if field != "updated_at"
                    ):
                        raise SyncConflict(
                            {"items": "A recorded sale line cannot be changed."}
                        )
                    versioned_update_or_create(
                        SaleItem,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Sales sync conflicts with an existing record in this shop."
            ) from error
        return {"sales": len(sales), "items": len(items)}

    @staticmethod
    def _staff(shop, client_id):
        if client_id is None:
            return None
        try:
            return StaffProfile.objects.get(shop=shop, client_id=client_id)
        except StaffProfile.DoesNotExist as error:
            raise serializers.ValidationError(
                {"staff_id": "The staff profile does not belong to this shop."}
            ) from error

    @staticmethod
    def _sale(shop, client_id):
        try:
            return Sale.objects.get(shop=shop, client_id=client_id)
        except Sale.DoesNotExist as error:
            raise serializers.ValidationError(
                {"sale_id": "The sale does not belong to this shop."}
            ) from error

    @staticmethod
    def _variant(shop, client_id):
        if client_id is None:
            return None
        try:
            return ProductVariant.objects.get(shop=shop, client_id=client_id)
        except ProductVariant.DoesNotExist as error:
            raise serializers.ValidationError(
                {"product_variant_id": "The variant does not belong to this shop."}
            ) from error


class SaleOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    payment_reference = serializers.CharField(read_only=True)
    receipt_number = serializers.CharField(read_only=True, allow_null=True)
    staff_id = serializers.UUIDField(source="staff.client_id", allow_null=True, read_only=True)

    class Meta:
        model = Sale
        fields = [
            "id",
            "payment_reference",
            "receipt_number",
            "staff_id",
            "subtotal_cents",
            "discount_cents",
            "total_cents",
            "status",
            "payment_status",
            "created_at",
            "updated_at",
            "deleted_at",
        ]


class SaleItemOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    sale_id = serializers.UUIDField(source="sale.client_id", read_only=True)
    product_variant_id = serializers.UUIDField(
        source="product_variant.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta:
        model = SaleItem
        fields = [
            "id",
            "sale_id",
            "product_variant_id",
            "product_name_snapshot",
            "variant_name_snapshot",
            "sku_snapshot",
            "barcode_snapshot",
            "quantity_milli_units",
            "unit_price_cents",
            "unit_cost_cents",
            "discount_cents",
            "subtotal_cents",
            "created_at",
            "updated_at",
            "deleted_at",
        ]


class SalesReturnInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    sale_id = serializers.UUIDField()
    staff_id = serializers.UUIDField(required=False, allow_null=True)
    cash_session_id = serializers.UUIDField(required=False, allow_null=True)
    refund_amount_cents = serializers.IntegerField(min_value=0)
    refund_method = serializers.ChoiceField(choices=SalesReturn.RefundMethod.choices)
    note = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class SalesReturnItemInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    return_id = serializers.UUIDField()
    sale_item_id = serializers.UUIDField()
    product_variant_id = serializers.UUIDField(required=False, allow_null=True)
    quantity_milli_units = serializers.IntegerField(min_value=1)
    refund_amount_cents = serializers.IntegerField(min_value=0)
    restocked = serializers.BooleanField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class SalesReturnSyncSerializer(serializers.Serializer):
    returns = SalesReturnInputSerializer(many=True, required=False)
    items = SalesReturnItemInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        returns = validated_data.get("returns", [])
        items = validated_data.get("items", [])
        request = self.context.get("request")
        if request is not None and request.user.role == "CASHIER":
            profile = StaffProfile.objects.filter(
                shop=shop,
                user=request.user,
                role=StaffProfile.Role.CASHIER,
                is_active=True,
                deleted_at__isnull=True,
            ).first()
            if profile is None or any(
                item.get("staff_id") != profile.client_id for item in returns
            ):
                raise PermissionDenied("Cashiers can sync only returns attributed to themselves.")
            return_ids = {item["id"] for item in returns}
            if any(item["return_id"] not in return_ids for item in items):
                raise PermissionDenied("Cashiers can sync only items for their own returns.")

        items_by_return = {}
        for item in items:
            items_by_return.setdefault(item["return_id"], []).append(item)
        for item in returns:
            line_total = sum(
                line["refund_amount_cents"]
                for line in items_by_return.get(item["id"], [])
            )
            if line_total != item["refund_amount_cents"]:
                raise serializers.ValidationError(
                    {"items": "Return line refunds must equal the return total."}
                )

        counts = {"returns": 0, "items": 0}
        try:
            with transaction.atomic():
                sale_ids = sorted(
                    {item["sale_id"] for item in returns},
                    key=str,
                )
                locked_sales = {
                    sale.client_id: sale
                    for sale in Sale.objects.select_for_update()
                    .filter(shop=shop, client_id__in=sale_ids)
                    .order_by("client_id")
                }
                missing_sale_ids = set(sale_ids) - set(locked_sales)
                if missing_sale_ids:
                    raise serializers.ValidationError(
                        {"sale_id": "The sale does not belong to this shop."}
                    )
                for item in returns:
                    values = dict(item)
                    client_id = values.pop("id")
                    sale_id = values.pop("sale_id")
                    staff_id = values.pop("staff_id", None)
                    cash_session_id = values.pop("cash_session_id", None)
                    sale = locked_sales[sale_id]
                    staff = self._related(StaffProfile, shop, staff_id, "staff_id")
                    cash_session = self._related(
                        CashSession,
                        shop,
                        cash_session_id,
                        "cash_session_id",
                    )
                    if (
                        values["refund_method"] != SalesReturn.RefundMethod.CASH
                        and cash_session is not None
                    ):
                        raise serializers.ValidationError(
                            {"cash_session_id": "Only cash refunds can belong to a cash session."}
                        )
                    existing = SalesReturn.objects.filter(
                        shop=shop,
                        client_id=client_id,
                    ).first()
                    defaults = {
                        **values,
                        "sale": sale,
                        "staff": staff,
                        "cash_session": cash_session,
                    }
                    if existing is not None:
                        if not self._matches(existing, defaults):
                            raise SyncConflict(
                                {"returns": "A return changed on another device."}
                            )
                        continue
                    if sale.status not in (Sale.Status.COMPLETED, Sale.Status.REFUNDED):
                        raise serializers.ValidationError(
                            {"sale_id": "Only completed sales can be returned."}
                        )
                    paid = Payment.objects.filter(
                        shop=shop,
                        sale=sale,
                        status=Payment.Status.COMPLETED,
                        deleted_at__isnull=True,
                    ).aggregate(total=Sum("amount_cents"))["total"] or 0
                    refunded = SalesReturn.objects.filter(
                        shop=shop,
                        sale=sale,
                        deleted_at__isnull=True,
                    ).aggregate(total=Sum("refund_amount_cents"))["total"] or 0
                    if refunded + values["refund_amount_cents"] > paid:
                        raise serializers.ValidationError(
                            {"refund_amount_cents": "Refund exceeds the amount paid."}
                        )
                    SalesReturn.objects.create(
                        shop=shop,
                        client_id=client_id,
                        **defaults,
                    )
                    counts["returns"] += 1

                for item in items:
                    values = dict(item)
                    client_id = values.pop("id")
                    return_id = values.pop("return_id")
                    sale_item_id = values.pop("sale_item_id")
                    variant_id = values.pop("product_variant_id", None)
                    return_record = self._related(
                        SalesReturn,
                        shop,
                        return_id,
                        "return_id",
                    )
                    sale_item = self._related(
                        SaleItem,
                        shop,
                        sale_item_id,
                        "sale_item_id",
                    )
                    if sale_item.sale_id != return_record.sale_id:
                        raise serializers.ValidationError(
                            {"sale_item_id": "The item does not belong to this sale."}
                        )
                    variant = self._related(
                        ProductVariant,
                        shop,
                        variant_id,
                        "product_variant_id",
                    )
                    if variant != sale_item.product_variant:
                        raise serializers.ValidationError(
                            {"product_variant_id": "The variant must match the sold item."}
                        )
                    if values["restocked"] and variant is None:
                        raise serializers.ValidationError(
                            {"restocked": "A returned item without a variant cannot be restocked."}
                        )
                    existing = SalesReturnItem.objects.filter(
                        shop=shop,
                        client_id=client_id,
                    ).first()
                    defaults = {
                        **values,
                        "return_record": return_record,
                        "sale_item": sale_item,
                        "product_variant": variant,
                    }
                    if existing is not None:
                        if not self._matches(existing, defaults):
                            raise SyncConflict(
                                {"items": "A return item changed on another device."}
                            )
                        continue
                    already_returned = SalesReturnItem.objects.filter(
                        shop=shop,
                        sale_item=sale_item,
                        deleted_at__isnull=True,
                    ).aggregate(total=Sum("quantity_milli_units"))["total"] or 0
                    already_refunded = SalesReturnItem.objects.filter(
                        shop=shop,
                        sale_item=sale_item,
                        deleted_at__isnull=True,
                    ).aggregate(total=Sum("refund_amount_cents"))["total"] or 0
                    if already_returned + values["quantity_milli_units"] > sale_item.quantity_milli_units:
                        raise serializers.ValidationError(
                            {"quantity_milli_units": "Return quantity exceeds the amount sold."}
                        )
                    net_total = sale_item.subtotal_cents - sale_item.discount_cents
                    max_refund = net_total * (
                        already_returned + values["quantity_milli_units"]
                    ) // sale_item.quantity_milli_units
                    if already_refunded + values["refund_amount_cents"] > max_refund:
                        raise serializers.ValidationError(
                            {"refund_amount_cents": "Refund exceeds the returned item's discounted value."}
                        )
                    SalesReturnItem.objects.create(
                        shop=shop,
                        client_id=client_id,
                        **defaults,
                    )
                    counts["items"] += 1
                for sale in locked_sales.values():
                    paid = Payment.objects.filter(
                        shop=shop,
                        sale=sale,
                        status=Payment.Status.COMPLETED,
                        deleted_at__isnull=True,
                    ).aggregate(total=Sum("amount_cents"))["total"] or 0
                    refunded = SalesReturn.objects.filter(
                        shop=shop,
                        sale=sale,
                        deleted_at__isnull=True,
                    ).aggregate(total=Sum("refund_amount_cents"))["total"] or 0
                    if paid > 0 and refunded >= paid:
                        sale.status = Sale.Status.REFUNDED
                        sale.payment_status = Sale.PaymentStatus.REFUNDED
                        sale.save(update_fields=["status", "payment_status"])
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Return sync conflicts with a record in this shop."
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

    @staticmethod
    def _matches(record, values):
        return all(getattr(record, field) == value for field, value in values.items())


class SalesReturnOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    sale_id = serializers.UUIDField(source="sale.client_id", read_only=True)
    staff_id = serializers.UUIDField(source="staff.client_id", allow_null=True, read_only=True)
    cash_session_id = serializers.UUIDField(
        source="cash_session.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta:
        model = SalesReturn
        fields = [
            "id", "sale_id", "staff_id", "cash_session_id", "refund_amount_cents", "refund_method",
            "note", "created_at", "updated_at", "deleted_at",
        ]


class SalesReturnItemOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    return_id = serializers.UUIDField(source="return_record.client_id", read_only=True)
    sale_item_id = serializers.UUIDField(source="sale_item.client_id", read_only=True)
    product_variant_id = serializers.UUIDField(
        source="product_variant.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta:
        model = SalesReturnItem
        fields = [
            "id", "return_id", "sale_item_id", "product_variant_id",
            "quantity_milli_units", "refund_amount_cents", "restocked",
            "created_at", "updated_at", "deleted_at",
        ]