import uuid

from rest_framework import serializers

from .models import (
    Expense,
    ExpenseActivity,
    ExpenseAttachment,
    ExpenseCategory,
    ExpenseNotification,
    ExpensePayment,
    ExpensePaymentRequest,
    ExpensePaymentReversal,
    RecurringExpense,
)


class ExpenseAttachmentOutputSerializer(serializers.ModelSerializer):
    download_path = serializers.SerializerMethodField()

    class Meta:
        model = ExpenseAttachment
        fields = (
            "id",
            "original_filename",
            "content_type",
            "file_size",
            "created_at",
            "download_path",
        )

    def get_download_path(self, attachment):
        return (
            f"expenses/{attachment.expense_id}/"
            f"attachments/{attachment.id}/"
        )


class ExpenseInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=160, trim_whitespace=True)
    category = serializers.CharField(max_length=80, trim_whitespace=True)
    category_id = serializers.IntegerField(required=False)
    description = serializers.CharField(required=False, allow_blank=True)
    supplier = serializers.CharField(max_length=160, required=False, allow_blank=True)
    amount_cents = serializers.IntegerField(min_value=1)
    expense_date = serializers.DateField(required=False)
    due_date = serializers.DateField(required=False, allow_null=True)
    payment_method = serializers.ChoiceField(
        choices=Expense.PaymentMethod.choices,
        required=False,
    )
    self_authorized = serializers.BooleanField(required=False, default=False)
    save_as_draft = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        shop = self.context["shop"]
        category_id = attrs.pop("category_id", None)
        category_name = attrs.get("category")
        if category_id is None and category_name is None:
            return attrs
        if category_id is not None:
            category = ExpenseCategory.objects.filter(
                pk=category_id,
                shop=shop,
                is_active=True,
            ).first()
        else:
            category = ExpenseCategory.objects.filter(
                shop=shop,
                name__iexact=category_name,
                is_active=True,
            ).first()
        if category is None:
            raise serializers.ValidationError(
                {"category": "Choose an active expense category."}
            )
        attrs["category_record"] = category
        attrs["category"] = category.name
        return attrs


class ExpenseCategoryInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, trim_whitespace=True)
    description = serializers.CharField(required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False, default=True)


class ExpensePaymentInputSerializer(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    amount_cents = serializers.IntegerField(min_value=1)
    method = serializers.ChoiceField(choices=ExpensePayment.Method.choices)
    payment_date = serializers.DateField()
    cash_session_id = serializers.UUIDField(required=False, allow_null=True)
    reference = serializers.CharField(max_length=100, required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True)
    provider_transaction_id = serializers.CharField(
        max_length=120,
        required=False,
        allow_blank=True,
    )

    def validate(self, attrs):
        if (
            attrs["method"] == ExpensePayment.Method.MPESA
            and attrs.get("cash_session_id") is not None
        ):
            raise serializers.ValidationError(
                {"cash_session_id": "M-Pesa payments do not use a cash session."}
            )
        if (
            attrs["method"] == ExpensePayment.Method.MPESA
            and not attrs.get("reference", "").strip()
        ):
            raise serializers.ValidationError(
                {"reference": "Enter the M-Pesa transaction reference."}
            )
        attrs["client_id"] = attrs.pop("id", None) or uuid.uuid4()
        return attrs


class ExpensePaymentRequestInputSerializer(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    amount_cents = serializers.IntegerField(min_value=1)
    payment_date = serializers.DateField()
    reference = serializers.CharField(max_length=100, required=False, allow_blank=True)
    notes = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        attrs["client_id"] = attrs.pop("id", None)
        if attrs["client_id"] is None:
            attrs["client_id"] = uuid.uuid4()
        return attrs


class ExpensePaymentReviewSerializer(serializers.Serializer):
    cash_session_id = serializers.UUIDField(required=False, allow_null=True)
    reason = serializers.CharField(required=False, allow_blank=True)


class ExpensePaymentReversalInputSerializer(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    amount_cents = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(trim_whitespace=True)
    cash_session_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        attrs["client_id"] = attrs.pop("id", None) or uuid.uuid4()
        return attrs


class RecurringExpenseInputSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=160, trim_whitespace=True)
    category = serializers.CharField(max_length=80, trim_whitespace=True)
    category_id = serializers.IntegerField(required=False)
    description = serializers.CharField(required=False, allow_blank=True)
    supplier = serializers.CharField(max_length=160, required=False, allow_blank=True)
    amount_cents = serializers.IntegerField(min_value=1)
    frequency = serializers.ChoiceField(choices=RecurringExpense.Frequency.choices)
    start_date = serializers.DateField()
    end_date = serializers.DateField(required=False, allow_null=True)
    due_days_after = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=0,
        max_value=365,
    )
    is_active = serializers.BooleanField(required=False, default=True)

    def validate(self, attrs):
        category_id = attrs.pop("category_id", None)
        category_name = attrs.get("category")
        if category_id is None and category_name is None:
            if (
                "start_date" in attrs
                and attrs.get("end_date")
                and attrs["end_date"] < attrs["start_date"]
            ):
                raise serializers.ValidationError(
                    {"end_date": "End date cannot be before start date."}
                )
            return attrs
        shop = self.context["shop"]
        category = (
            ExpenseCategory.objects.filter(
                pk=category_id,
                shop=shop,
                is_active=True,
            ).first()
            if category_id is not None
            else ExpenseCategory.objects.filter(
                shop=shop,
                name__iexact=category_name,
                is_active=True,
            ).first()
        )
        if category is None:
            raise serializers.ValidationError(
                {"category": "Choose an active expense category."}
            )
        if (
            attrs.get("end_date")
            and attrs.get("start_date")
            and attrs["end_date"] < attrs["start_date"]
        ):
            raise serializers.ValidationError(
                {"end_date": "End date cannot be before start date."}
            )
        attrs["category"] = category.name
        attrs["next_generation_date"] = attrs["start_date"]
        return attrs


class ExpensePaymentOutputSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.SerializerMethodField()
    net_reversed_cents = serializers.SerializerMethodField()
    cash_movement = serializers.SerializerMethodField()
    reversals = serializers.SerializerMethodField()
    carry_forward_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = ExpensePayment
        fields = [
            "id",
            "client_id",
            "amount_cents",
            "method",
            "payment_date",
            "carry_forward_id",
            "reference",
            "notes",
            "provider",
            "provider_transaction_id",
            "verification_status",
            "recorded_by_name",
            "net_reversed_cents",
            "reversals",
            "cash_movement",
            "created_at",
        ]

    def get_recorded_by_name(self, payment):
        user = payment.recorded_by
        return user.get_full_name() or user.username if user else None

    def get_net_reversed_cents(self, payment):
        reversals = payment.reversals.all()
        as_of = self.context.get("as_of")
        if as_of is not None:
            reversals = reversals.filter(created_at__date__lte=as_of)
        return sum(row.amount_cents for row in reversals)

    def get_reversals(self, payment):
        reversals = payment.reversals.all()
        as_of = self.context.get("as_of")
        if as_of is not None:
            reversals = reversals.filter(created_at__date__lte=as_of)
        return [
            {
                "id": str(reversal.id),
                "amount_cents": reversal.amount_cents,
                "reason": reversal.reason,
                "reversed_by": (
                    reversal.reversed_by.get_full_name()
                    or reversal.reversed_by.username
                    if reversal.reversed_by
                    else None
                ),
                "created_at": reversal.created_at.isoformat(),
            }
            for reversal in reversals
        ]

    def get_cash_movement(self, payment):
        try:
            movement = payment.cash_movement
        except AttributeError:
            return None
        as_of = self.context.get("as_of")
        if as_of is not None and movement.created_at.date() > as_of:
            return None
        return {
            "id": str(movement.client_id),
            "cash_session_id": str(movement.cash_session.client_id),
            "staff_id": str(movement.staff.client_id),
            "expense_payment_id": str(payment.client_id),
            "expense_reversal_id": None,
            "movement_type": movement.movement_type,
            "amount_cents": movement.amount_cents,
            "note": movement.note,
            "created_at": movement.created_at.isoformat(),
        }


class ExpensePaymentRequestOutputSerializer(serializers.ModelSerializer):
    submitted_by_name = serializers.SerializerMethodField()
    reviewed_by_name = serializers.SerializerMethodField()
    payment = serializers.SerializerMethodField()

    class Meta:
        model = ExpensePaymentRequest
        fields = [
            "id",
            "client_id",
            "amount_cents",
            "payment_date",
            "reference",
            "notes",
            "status",
            "review_reason",
            "submitted_by_name",
            "reviewed_by_name",
            "payment",
            "submitted_at",
            "reviewed_at",
        ]

    @staticmethod
    def get_submitted_by_name(request):
        user = request.submitted_by
        return user.get_full_name() or user.username if user else None

    @staticmethod
    def get_reviewed_by_name(request):
        user = request.reviewed_by
        return user.get_full_name() or user.username if user else None

    @staticmethod
    def get_payment(request):
        try:
            payment = request.posted_payment
        except AttributeError:
            return None
        return ExpensePaymentOutputSerializer(payment).data


class ExpenseActivityOutputSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()
    payment_id = serializers.UUIDField(
        source="payment.id",
        allow_null=True,
        read_only=True,
    )
    payment_request_id = serializers.UUIDField(
        source="payment_request.id",
        allow_null=True,
        read_only=True,
    )
    reversal_id = serializers.UUIDField(
        source="reversal.id",
        allow_null=True,
        read_only=True,
    )

    class Meta:
        model = ExpenseActivity
        fields = [
            "id",
            "event_type",
            "actor_name",
            "payment_id",
            "payment_request_id",
            "reversal_id",
            "reason",
            "before_after",
            "created_at",
        ]

    @staticmethod
    def get_actor_name(activity):
        user = activity.actor
        return user.get_full_name() or user.username if user else None


class ExpenseNotificationOutputSerializer(serializers.ModelSerializer):
    expense_title = serializers.CharField(source="expense.title", read_only=True)

    class Meta:
        model = ExpenseNotification
        fields = [
            "id",
            "expense_id",
            "expense_title",
            "event_type",
            "message",
            "created_at",
            "read_at",
        ]
