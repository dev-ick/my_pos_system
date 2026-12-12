from django.db import IntegrityError, transaction
from rest_framework import serializers

from apps.accounts.sync import versioned_update_or_create
from apps.cash_management.models import CashSession
from apps.sales.models import Sale

from .models import Payment


class PaymentSyncInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    sale_id = serializers.UUIDField()
    cash_session_id = serializers.UUIDField(required=False, allow_null=True)
    amount_cents = serializers.IntegerField(min_value=1)
    cash_tendered_cents = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=0,
    )
    change_given_cents = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=0,
    )
    method = serializers.ChoiceField(choices=Payment.Method.choices)
    reference = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=100)
    status = serializers.ChoiceField(choices=Payment.Status.choices)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        tendered = attrs.get("cash_tendered_cents")
        change = attrs.get("change_given_cents")
        if (
            attrs["method"] == Payment.Method.MPESA_C2B
            and attrs["status"] != Payment.Status.PENDING
        ):
            raise serializers.ValidationError(
                {"status": "C2B payments can only be finalized by a Safaricom callback."}
            )
        if tendered is not None or change is not None:
            if (
                attrs["method"] != Payment.Method.CASH
                or tendered is None
                or change is None
                or tendered - attrs["amount_cents"] != change
            ):
                raise serializers.ValidationError(
                    "Cash tender and change must match a cash payment."
                )
        if (
            attrs.get("cash_session_id") is not None
            and attrs["method"] != Payment.Method.CASH
        ):
            raise serializers.ValidationError(
                {"cash_session_id": "Only cash payments can belong to a cash session."}
            )
        return attrs


class PaymentSyncSerializer(serializers.Serializer):
    payments = PaymentSyncInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        items = validated_data.get("payments", [])
        try:
            with transaction.atomic():
                for item in items:
                    values = dict(item)
                    client_id = values.pop("id")
                    sale_id = values.pop("sale_id")
                    cash_session_id = values.pop("cash_session_id", None)
                    try:
                        values["sale"] = Sale.objects.get(
                            shop=shop,
                            client_id=sale_id,
                        )
                    except Sale.DoesNotExist as error:
                        raise serializers.ValidationError(
                            {"sale_id": "The sale does not belong to this shop."}
                        ) from error
                    values["cash_session"] = self._cash_session(
                        shop,
                        cash_session_id,
                    )

                    payment = Payment.objects.filter(
                        shop=shop,
                        client_id=client_id,
                    ).first()
                    if payment is not None and payment.source != Payment.Source.LOCAL:
                        if payment.sale != values["sale"]:
                            raise serializers.ValidationError(
                                "A provider payment ID cannot be reassigned."
                            )
                        continue
                    if payment is not None and payment.status == Payment.Status.COMPLETED:
                        changed_fields = [
                            field
                            for field, value in values.items()
                            if field != "updated_at"
                            and getattr(payment, field) != value
                        ]
                        if changed_fields:
                            raise SyncConflict(
                                {"payments": "A completed payment cannot be changed through sync."}
                            )
                    if (
                        values.get("deleted_at") is not None
                        and values["status"] == Payment.Status.COMPLETED
                        and (
                            payment is None
                            or payment.status != Payment.Status.COMPLETED
                            or payment.deleted_at != values["deleted_at"]
                        )
                    ):
                        raise serializers.ValidationError(
                            {"deleted_at": "Completed payments cannot be deleted through sync."}
                        )
                    versioned_update_or_create(
                        Payment,
                        shop=shop,
                        client_id=client_id,
                        defaults={
                            **values,
                            "source": Payment.Source.LOCAL,
                        },
                        updated_at=values.get("updated_at"),
                    )
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Payment sync conflicts with an existing record in this shop."
            ) from error
        return {"payments": len(items)}

    @staticmethod
    def _cash_session(shop, client_id):
        if client_id is None:
            return None
        try:
            return CashSession.objects.get(shop=shop, client_id=client_id)
        except CashSession.DoesNotExist as error:
            raise serializers.ValidationError(
                {"cash_session_id": "The cash session does not belong to this shop."}
            ) from error


class StkPushInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    sale_id = serializers.UUIDField()
    phone_number = serializers.CharField(max_length=30)


class C2BReceiptVerificationInputSerializer(serializers.Serializer):
    payment_id = serializers.UUIDField()
    sale_id = serializers.UUIDField()
    receipt_number = serializers.RegexField(
        regex=r"^[A-Za-z0-9]{6,20}$",
        max_length=20,
    )

    def validate_receipt_number(self, value):
        return value.upper()


class PaymentOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    sale_id = serializers.UUIDField(source="sale.client_id", read_only=True)
    cash_session_id = serializers.UUIDField(
        source="cash_session.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta:
        model = Payment
        fields = [
            "id",
            "sale_id",
            "cash_session_id",
            "amount_cents",
            "cash_tendered_cents",
            "change_given_cents",
            "method",
            "reference",
            "status",
            "source",
            "phone_number",
            "provider_receipt_number",
            "created_at",
            "updated_at",
            "deleted_at",
        ]