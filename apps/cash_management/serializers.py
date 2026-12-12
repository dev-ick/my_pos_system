from django.db import IntegrityError, transaction
from rest_framework import serializers

from apps.accounts.sync import SyncConflict
from apps.expenses.models import ExpensePayment, ExpensePaymentReversal
from apps.payments.models import Payment
from apps.sales.models import SalesReturn
from apps.staff.models import StaffProfile

from .models import CashMovement, CashSession


class CashSessionInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    device_id = serializers.UUIDField()
    staff_id = serializers.UUIDField()
    opening_float_cents = serializers.IntegerField(min_value=0)
    status = serializers.ChoiceField(choices=CashSession.Status.choices)
    closed_by_staff_id = serializers.UUIDField(required=False, allow_null=True)
    counted_cash_cents = serializers.IntegerField(
        min_value=0,
        required=False,
        allow_null=True,
    )
    expected_cash_cents = serializers.IntegerField(
        min_value=0,
        required=False,
        allow_null=True,
    )
    variance_cents = serializers.IntegerField(required=False, allow_null=True)
    opened_at = serializers.DateTimeField()
    closed_at = serializers.DateTimeField(required=False, allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs["status"] == CashSession.Status.OPEN:
            closure_fields = (
                "closed_by_staff_id",
                "counted_cash_cents",
                "expected_cash_cents",
                "variance_cents",
                "closed_at",
            )
            if any(attrs.get(field) is not None for field in closure_fields):
                raise serializers.ValidationError(
                    "An open cash session cannot include closing details."
                )
        else:
            required = (
                "closed_by_staff_id",
                "counted_cash_cents",
                "expected_cash_cents",
                "variance_cents",
                "closed_at",
            )
            if any(attrs.get(field) is None for field in required):
                raise serializers.ValidationError(
                    "A closed session must include its closing staff, cash count, expected balance, variance, and close time."
                )
            if attrs["closed_at"] < attrs["opened_at"]:
                raise serializers.ValidationError(
                    {"closed_at": "A cash session cannot close before it opens."}
                )
            if (
                attrs["variance_cents"]
                != attrs["counted_cash_cents"] - attrs["expected_cash_cents"]
            ):
                raise serializers.ValidationError(
                    {"variance_cents": "Variance must equal counted minus expected cash."}
                )
        return attrs


class CashMovementInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    cash_session_id = serializers.UUIDField()
    staff_id = serializers.UUIDField()
    payment_id = serializers.UUIDField(required=False, allow_null=True)
    sales_return_id = serializers.UUIDField(required=False, allow_null=True)
    expense_payment_id = serializers.UUIDField(required=False, allow_null=True)
    expense_reversal_id = serializers.UUIDField(required=False, allow_null=True)
    movement_type = serializers.ChoiceField(choices=CashMovement.MovementType.choices)
    amount_cents = serializers.IntegerField(min_value=1)
    tendered_cents = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    change_cents = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    note = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        movement_type = attrs["movement_type"]
        payment_id = attrs.get("payment_id")
        return_id = attrs.get("sales_return_id")
        expense_payment_id = attrs.get("expense_payment_id")
        expense_reversal_id = attrs.get("expense_reversal_id")
        tendered = attrs.get("tendered_cents")
        change = attrs.get("change_cents")
        if movement_type == CashMovement.MovementType.CASH_SALE:
            if payment_id is None or return_id is not None:
                raise serializers.ValidationError(
                    "A cash sale movement must link to a payment only."
                )
            if tendered is None or change is None:
                raise serializers.ValidationError(
                    "A cash sale movement must include tendered and change amounts."
                )
            if tendered - attrs["amount_cents"] != change:
                raise serializers.ValidationError(
                    {"change_cents": "Change must equal tendered minus the cash sale amount."}
                )
        elif movement_type == CashMovement.MovementType.CASH_REFUND:
            if return_id is None or payment_id is not None:
                raise serializers.ValidationError(
                    "A cash refund movement must link to a return only."
                )
            if tendered is not None or change is not None:
                raise serializers.ValidationError(
                    "Cash refunds cannot include sale tender or change."
                )
        elif movement_type == CashMovement.MovementType.EXPENSE_PAYMENT:
            if (
                expense_payment_id is None
                or payment_id is not None
                or return_id is not None
                or expense_reversal_id is not None
            ):
                raise serializers.ValidationError(
                    "An expense payment movement must link to an expense payment only."
                )
            if tendered is not None or change is not None:
                raise serializers.ValidationError(
                    "Expense payments cannot include sale tender or change."
                )
        elif movement_type == CashMovement.MovementType.EXPENSE_REVERSAL:
            if (
                expense_reversal_id is None
                or payment_id is not None
                or return_id is not None
                or expense_payment_id is not None
            ):
                raise serializers.ValidationError(
                    "An expense reversal movement must link to an expense reversal only."
                )
            if tendered is not None or change is not None:
                raise serializers.ValidationError(
                    "Expense reversals cannot include sale tender or change."
                )
        elif (
            payment_id is not None
            or return_id is not None
            or expense_payment_id is not None
            or expense_reversal_id is not None
        ):
            raise serializers.ValidationError(
                "Manual cash movements cannot link to a sale or expense payment."
            )
        return attrs


class CashSyncSerializer(serializers.Serializer):
    sessions = CashSessionInputSerializer(many=True, required=False)
    movements = CashMovementInputSerializer(many=True, required=False)

    def create(self, validated_data):
        shop = self.context["shop"]
        sessions = validated_data.get("sessions", [])
        movements = validated_data.get("movements", [])
        counts = {"sessions": 0, "movements": 0}
        try:
            with transaction.atomic():
                for item in sessions:
                    values = dict(item)
                    client_id = values.pop("id")
                    staff_id = values.pop("staff_id")
                    closed_by_id = values.pop("closed_by_staff_id", None)
                    defaults = {
                        **values,
                        "shop": shop,
                        "staff": self._staff(shop, staff_id),
                        "closed_by": self._staff(shop, closed_by_id),
                    }
                    if (
                        defaults["status"] == CashSession.Status.OPEN
                        and not defaults["staff"].is_active
                    ):
                        raise serializers.ValidationError(
                            {"staff_id": "An open cash session requires an active staff member."}
                        )
                    existing = CashSession.objects.select_for_update().filter(
                        shop=shop,
                        client_id=client_id,
                    ).first()
                    if existing is not None:
                        immutable = (
                            "device_id",
                            "staff",
                            "opening_float_cents",
                            "opened_at",
                            "created_at",
                        )
                        if any(
                            getattr(existing, field) != defaults[field]
                            for field in immutable
                        ):
                            raise SyncConflict(
                                {"sessions": "An opened cash session cannot be changed."}
                            )
                        if existing.status == CashSession.Status.CLOSED:
                            if defaults["status"] == CashSession.Status.OPEN:
                                continue
                            if not self._matches(existing, defaults):
                                raise SyncConflict(
                                    {"sessions": "A closed cash session cannot be changed."}
                                )
                            continue
                        if defaults["status"] == CashSession.Status.CLOSED:
                            self._validate_closed_ledger(existing, defaults)
                    CashSession.objects.update_or_create(
                        shop=shop,
                        client_id=client_id,
                        defaults=defaults,
                    )
                    counts["sessions"] += 1

                for item in movements:
                    values = dict(item)
                    client_id = values.pop("id")
                    session_id = values.pop("cash_session_id")
                    staff_id = values.pop("staff_id")
                    payment_id = values.pop("payment_id", None)
                    return_id = values.pop("sales_return_id", None)
                    expense_payment_id = values.pop("expense_payment_id", None)
                    expense_reversal_id = values.pop("expense_reversal_id", None)
                    session = self._session(shop, session_id)
                    staff = self._staff(shop, staff_id)
                    if staff != session.staff:
                        raise serializers.ValidationError(
                            {"staff_id": "Cash movement staff must match the session handler."}
                        )
                    if values["created_at"] < session.opened_at:
                        raise serializers.ValidationError(
                            {"created_at": "A movement cannot predate its cash session."}
                        )
                    if session.closed_at is not None and values["created_at"] > session.closed_at:
                        raise serializers.ValidationError(
                            {"created_at": "A movement cannot postdate its closed cash session."}
                        )
                    payment = self._payment(shop, payment_id)
                    sales_return = self._sales_return(shop, return_id)
                    expense_payment = self._expense_payment(
                        shop,
                        expense_payment_id,
                    )
                    expense_reversal = self._expense_reversal(
                        shop,
                        expense_reversal_id,
                    )
                    self._validate_linked_record(
                        values,
                        session,
                        payment,
                        sales_return,
                        expense_payment,
                        expense_reversal,
                    )
                    defaults = {
                        **values,
                        "shop": shop,
                        "cash_session": session,
                        "staff": staff,
                        "payment": payment,
                        "sales_return": sales_return,
                        "expense_payment": expense_payment,
                        "expense_reversal": expense_reversal,
                    }
                    existing = CashMovement.objects.filter(
                        shop=shop,
                        client_id=client_id,
                    ).first()
                    if existing is not None and not self._matches(existing, defaults):
                        raise SyncConflict(
                            {"movements": "A recorded cash movement cannot be changed."}
                        )
                    if existing is None:
                        CashMovement.objects.create(
                            client_id=client_id,
                            **defaults,
                        )
                        counts["movements"] += 1
                for item in sessions:
                    if item["status"] == CashSession.Status.CLOSED:
                        session = self._session(shop, item["id"])
                        self._validate_closed_ledger(
                            session,
                            {
                                "status": item["status"],
                                "expected_cash_cents": item["expected_cash_cents"],
                            },
                        )
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Cash sync conflicts with an existing record in this shop."
            ) from error
        return counts

    @staticmethod
    def _validate_closed_ledger(session, values):
        incoming = values.get("expected_cash_cents")
        if incoming is None:
            return
        balance = session.opening_float_cents
        for movement in session.movements.filter(deleted_at__isnull=True):
            if movement.movement_type in (
                CashMovement.MovementType.CASH_SALE,
                CashMovement.MovementType.OWNER_CASH_IN,
                CashMovement.MovementType.OTHER_CASH_IN,
                CashMovement.MovementType.EXPENSE_REVERSAL,
            ):
                balance += movement.amount_cents
            else:
                balance -= movement.amount_cents
        if balance != incoming:
            raise SyncConflict(
                {"sessions": "The cash session balance does not match its synced movements."}
            )

    @staticmethod
    def _validate_linked_record(
        values,
        session,
        payment,
        sales_return,
        expense_payment,
        expense_reversal,
    ):
        movement_type = values["movement_type"]
        if movement_type == CashMovement.MovementType.CASH_SALE:
            if (
                payment is None
                or payment.method != Payment.Method.CASH
                or payment.status != Payment.Status.COMPLETED
                or payment.cash_session_id != session.id
                or payment.amount_cents != values["amount_cents"]
                or payment.cash_tendered_cents != values.get("tendered_cents")
                or payment.change_given_cents != values.get("change_cents")
            ):
                raise serializers.ValidationError(
                    {"payment_id": "Cash sale movement must match its completed cash payment."}
                )
        elif movement_type == CashMovement.MovementType.CASH_REFUND:
            if (
                sales_return is None
                or sales_return.refund_method != SalesReturn.RefundMethod.CASH
                or sales_return.cash_session_id != session.id
                or sales_return.refund_amount_cents != values["amount_cents"]
            ):
                raise serializers.ValidationError(
                    {"sales_return_id": "Cash refund movement must match its cash return."}
                )
        elif movement_type == CashMovement.MovementType.EXPENSE_PAYMENT:
            if (
                expense_payment is None
                or expense_payment.method != ExpensePayment.Method.CASH
                or expense_payment.amount_cents != values["amount_cents"]
                or expense_payment.shop_id != session.shop_id
            ):
                raise serializers.ValidationError(
                    {"expense_payment_id": "Movement must match a confirmed cash expense payment."}
                )
        elif movement_type == CashMovement.MovementType.EXPENSE_REVERSAL:
            if (
                expense_reversal is None
                or expense_reversal.payment.method != ExpensePayment.Method.CASH
                or expense_reversal.amount_cents != values["amount_cents"]
                or expense_reversal.payment.shop_id != session.shop_id
            ):
                raise serializers.ValidationError(
                    {"expense_reversal_id": "Movement must match a cash expense payment reversal."}
                )

    @staticmethod
    def _matches(record, values):
        return all(getattr(record, key) == value for key, value in values.items())

    @staticmethod
    def _staff(shop, client_id):
        if client_id is None:
            return None
        try:
            return StaffProfile.objects.get(shop=shop, client_id=client_id)
        except StaffProfile.DoesNotExist as error:
            raise serializers.ValidationError(
                {"staff_id": "Staff member does not belong to this shop."}
            ) from error

    @staticmethod
    def _session(shop, client_id):
        try:
            return CashSession.objects.get(shop=shop, client_id=client_id)
        except CashSession.DoesNotExist as error:
            raise serializers.ValidationError(
                {"cash_session_id": "Cash session does not belong to this shop."}
            ) from error

    @staticmethod
    def _payment(shop, client_id):
        if client_id is None:
            return None
        try:
            return Payment.objects.get(shop=shop, client_id=client_id)
        except Payment.DoesNotExist as error:
            raise serializers.ValidationError(
                {"payment_id": "Payment does not belong to this shop."}
            ) from error

    @staticmethod
    def _sales_return(shop, client_id):
        if client_id is None:
            return None
        try:
            return SalesReturn.objects.get(shop=shop, client_id=client_id)
        except SalesReturn.DoesNotExist as error:
            raise serializers.ValidationError(
                {"sales_return_id": "Return does not belong to this shop."}
            ) from error

    @staticmethod
    def _expense_payment(shop, client_id):
        if client_id is None:
            return None
        try:
            return ExpensePayment.objects.get(shop=shop, client_id=client_id)
        except ExpensePayment.DoesNotExist as error:
            raise serializers.ValidationError(
                {"expense_payment_id": "Expense payment does not belong to this shop."}
            ) from error

    @staticmethod
    def _expense_reversal(shop, client_id):
        if client_id is None:
            return None
        try:
            return ExpensePaymentReversal.objects.select_related("payment").get(
                payment__shop=shop,
                id=client_id,
            )
        except ExpensePaymentReversal.DoesNotExist as error:
            raise serializers.ValidationError(
                {"expense_reversal_id": "Expense payment reversal does not belong to this shop."}
            ) from error


class CashSessionOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    staff_id = serializers.UUIDField(source="staff.client_id", read_only=True)
    closed_by_staff_id = serializers.UUIDField(
        source="closed_by.client_id",
        allow_null=True,
        read_only=True,
    )

    class Meta:
        model = CashSession
        fields = [
            "id",
            "device_id",
            "staff_id",
            "opening_float_cents",
            "status",
            "closed_by_staff_id",
            "counted_cash_cents",
            "expected_cash_cents",
            "variance_cents",
            "opened_at",
            "closed_at",
            "created_at",
            "updated_at",
            "deleted_at",
        ]


class CashMovementOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)
    cash_session_id = serializers.UUIDField(
        source="cash_session.client_id",
        read_only=True,
    )
    staff_id = serializers.UUIDField(source="staff.client_id", read_only=True)
    payment_id = serializers.UUIDField(
        source="payment.client_id",
        allow_null=True,
        read_only=True,
    )
    sales_return_id = serializers.UUIDField(
        source="sales_return.client_id",
        allow_null=True,
        read_only=True,
    )
    expense_payment_id = serializers.UUIDField(
        source="expense_payment.client_id",
        allow_null=True,
        read_only=True,
    )
    expense_reversal_id = serializers.UUIDField(
        source="expense_reversal.id",
        allow_null=True,
        read_only=True,
    )
    recorded_by_user_id = serializers.IntegerField(
        source="recorded_by_id",
        allow_null=True,
        read_only=True,
    )

    class Meta:
        model = CashMovement
        fields = [
            "id",
            "cash_session_id",
            "staff_id",
            "payment_id",
            "sales_return_id",
            "expense_payment_id",
            "expense_reversal_id",
            "recorded_by_user_id",
            "movement_type",
            "amount_cents",
            "tendered_cents",
            "change_cents",
            "note",
            "created_at",
            "updated_at",
            "deleted_at",
        ]
