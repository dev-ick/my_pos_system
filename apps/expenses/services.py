import calendar
from datetime import date, timedelta
import uuid

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.accounts.models import User
from apps.audit.services import record_event
from apps.cash_management.models import CashMovement, CashSession

from .models import (
    Expense,
    ExpenseActivity,
    ExpenseCarryForward,
    ExpenseCategory,
    ExpenseNotification,
    ExpensePeriod,
    ExpensePayment,
    ExpensePaymentReversal,
    ExpensePaymentRequest,
    RecurringExpense,
)


def net_paid_cents(expense, *, as_of=None):
    payments = ExpensePayment.objects.filter(expense=expense)
    if as_of is not None:
        payments = payments.filter(payment_date__lte=as_of)
    confirmed = payments.aggregate(total=Sum("amount_cents"))["total"] or 0
    reversals = ExpensePaymentReversal.objects.filter(payment__expense=expense)
    if as_of is not None:
        reversals = reversals.filter(
            payment__payment_date__lte=as_of,
            created_at__date__lte=as_of,
        )
    reversed_cents = reversals.aggregate(total=Sum("amount_cents"))["total"] or 0
    return confirmed - reversed_cents


def payment_status(expense, *, on_date=None, as_of=None):
    paid = net_paid_cents(expense, as_of=as_of)
    outstanding = max(expense.amount_cents - paid, 0)
    if outstanding == 0:
        status = "PAID"
    elif paid:
        status = "PARTIALLY_PAID"
    else:
        status = "UNPAID"
    overdue = bool(
        outstanding
        and expense.due_date
        and expense.due_date < (on_date or timezone.localdate())
    )
    return {
        "payment_status": status,
        "total_paid_cents": paid,
        "outstanding_cents": expense.amount_cents - paid,
        "overdue": overdue,
    }


@transaction.atomic
def ensure_expense_period(*, shop, today=None):
    today = today or timezone.localdate()
    period, _ = ExpensePeriod.objects.get_or_create(
        shop=shop,
        year=today.year,
        month=today.month,
    )
    ExpensePeriod.objects.filter(
        shop=shop,
        closed_at__isnull=True,
    ).filter(
        Q(year__lt=today.year) | Q(year=today.year, month__lt=today.month)
    ).update(closed_at=timezone.now())
    return period


@transaction.atomic
def ensure_current_carry_forwards(*, shop, today=None):
    today = today or timezone.localdate()
    period = ensure_expense_period(shop=shop, today=today)
    ensure_period_carry_forwards(shop=shop, period=period)
    return period


@transaction.atomic
def ensure_period_carry_forwards(*, shop, period):
    period_start = date(period.year, period.month, 1)
    as_of = period_start - timedelta(days=1)
    expenses = Expense.objects.filter(
        shop=shop,
        expense_date__lt=period_start,
        approval_status=Expense.ApprovalStatus.APPROVED,
        source_expense__isnull=True,
        deleted_at__isnull=True,
    )
    for expense in expenses.iterator():
        outstanding = expense.amount_cents - net_paid_cents(expense, as_of=as_of)
        if outstanding > 0:
            ExpenseCarryForward.objects.get_or_create(
                period=period,
                expense=expense,
                defaults={"amount_cents": outstanding},
            )
    return period


def carry_forward_outstanding(carry_forward, *, as_of=None):
    payments = ExpensePayment.objects.filter(carry_forward=carry_forward)
    if as_of is not None:
        payments = payments.filter(payment_date__lte=as_of)
    paid = payments.aggregate(total=Sum("amount_cents"))["total"] or 0
    reversals = ExpensePaymentReversal.objects.filter(
        payment__carry_forward=carry_forward
    )
    if as_of is not None:
        reversals = reversals.filter(
            payment__payment_date__lte=as_of,
            created_at__date__lte=as_of,
        )
    reversed_cents = reversals.aggregate(total=Sum("amount_cents"))["total"] or 0
    return carry_forward.amount_cents - paid + reversed_cents


def require_current_period_date(value, *, field, today=None, allow_future=False):
    today = today or timezone.localdate()
    if (value.year, value.month) != (today.year, today.month):
        raise ValidationError(
            {field: "Expenses and payments must be recorded in the current month."}
        )
    if not allow_future and value > today:
        raise ValidationError({field: "The date cannot be in the future."})


def record_activity(
    *,
    expense,
    actor,
    event_type,
    reason="",
    payment=None,
    payment_request=None,
    reversal=None,
    before_after=None,
):
    activity = ExpenseActivity.objects.create(
        shop=expense.shop,
        expense=expense,
        actor=actor,
        event_type=event_type,
        reason=reason,
        payment=payment,
        payment_request=payment_request,
        reversal=reversal,
        before_after=before_after or {},
    )
    record_event(
        shop=expense.shop,
        actor=actor,
        event_type=f"expense.{event_type.lower()}",
        entity_type="expenses",
        entity_client_id=expense.id,
        metadata={
            "activity_id": activity.id,
            "payment_id": str(payment.id) if payment else None,
            "payment_request_id": (
                str(payment_request.id) if payment_request else None
            ),
            "reversal_id": str(reversal.id) if reversal else None,
            "reason": reason,
            "before_after": before_after or {},
        },
    )
    return activity


def notify_managers(*, shop, expense, event_type, message, idempotency_key):
    managers = User.objects.filter(
        shop=shop,
        is_active=True,
        role__in=[User.Role.OWNER, User.Role.MANAGER],
    )
    ExpenseNotification.objects.bulk_create(
        [
            ExpenseNotification(
                shop=shop,
                recipient=manager,
                expense=expense,
                event_type=event_type,
                idempotency_key=f"{idempotency_key}:{manager.pk}",
                message=message,
            )
            for manager in managers
        ],
        ignore_conflicts=True,
    )


def notify_user(*, user, expense, event_type, message, idempotency_key):
    if user is None:
        return
    ExpenseNotification.objects.get_or_create(
        recipient=user,
        idempotency_key=idempotency_key,
        defaults={
            "shop": expense.shop,
            "expense": expense,
            "event_type": event_type,
            "message": message,
        },
    )


@transaction.atomic
def approve_expense(*, expense_id, shop, actor):
    expense = Expense.objects.select_for_update().get(pk=expense_id, shop=shop)
    if expense.approval_status != Expense.ApprovalStatus.PENDING_APPROVAL:
        raise ValidationError({"status": "Only pending expenses can be approved."})
    today = timezone.localdate()
    if expense.expense_date < date(today.year, today.month, 1):
        now = timezone.now()
        adjustment = Expense.objects.create(
            shop=shop,
            source_expense=expense,
            category_record=expense.category_record,
            recurring_expense=expense.recurring_expense,
            recurrence_date=expense.recurrence_date,
            created_by=expense.created_by,
            title=expense.title,
            category=expense.category,
            description=expense.description,
            supplier=expense.supplier,
            amount_cents=expense.amount_cents,
            payment_method=expense.payment_method,
            expense_date=today,
            due_date=expense.due_date,
            approval_status=Expense.ApprovalStatus.APPROVED,
            approved_by=actor,
            approved_at=now,
            created_at=now,
            updated_at=now,
        )
        expense.approval_status = Expense.ApprovalStatus.CANCELLED
        expense.updated_at = now
        expense.save(update_fields=["approval_status", "updated_at"])
        record_activity(
            expense=expense,
            actor=actor,
            event_type=ExpenseActivity.EventType.CANCELLED,
            reason="Period closed; approved as a current-month adjustment.",
            before_after={"adjustment_id": str(adjustment.pk)},
        )
        activity = record_activity(
            expense=adjustment,
            actor=actor,
            event_type=ExpenseActivity.EventType.APPROVED,
            reason=f"Adjustment for expense {expense.pk} from a closed period.",
        )
        if expense.created_by_id and expense.created_by_id != actor.pk:
            notify_user(
                user=expense.created_by,
                expense=adjustment,
                event_type="EXPENSE_APPROVED_AS_ADJUSTMENT",
                message=(
                    f'"{expense.title}" was approved as a current-month '
                    "adjustment because its original period is closed."
                ),
                idempotency_key=f"activity:{activity.pk}",
            )
        return adjustment
    expense.approval_status = Expense.ApprovalStatus.APPROVED
    expense.approved_by = actor
    expense.approved_at = timezone.now()
    expense.updated_at = timezone.now()
    expense.save(
        update_fields=["approval_status", "approved_by", "approved_at", "updated_at"]
    )
    activity = record_activity(
        expense=expense,
        actor=actor,
        event_type=ExpenseActivity.EventType.APPROVED,
    )
    if expense.created_by_id and expense.created_by_id != actor.pk:
        notify_user(
            user=expense.created_by,
            expense=expense,
            event_type="EXPENSE_APPROVED",
            message=f'Your expense "{expense.title}" was approved.',
            idempotency_key=f"activity:{activity.pk}",
        )
    return expense


@transaction.atomic
def reject_expense(*, expense_id, shop, actor, reason):
    reason = reason.strip()
    if not reason:
        raise ValidationError({"reason": "A rejection reason is required."})
    expense = Expense.objects.select_for_update().get(pk=expense_id, shop=shop)
    if expense.approval_status != Expense.ApprovalStatus.PENDING_APPROVAL:
        raise ValidationError({"status": "Only pending expenses can be rejected."})
    today = timezone.localdate()
    if expense.expense_date < date(today.year, today.month, 1):
        raise ValidationError(
            {
                "status": (
                    "This expense belongs to a closed month and cannot be changed. "
                    "Approve it only if it should be recorded as a current-month adjustment."
                )
            }
        )
    expense.approval_status = Expense.ApprovalStatus.REJECTED
    expense.updated_at = timezone.now()
    expense.save(update_fields=["approval_status", "updated_at"])
    activity = record_activity(
        expense=expense,
        actor=actor,
        event_type=ExpenseActivity.EventType.REJECTED,
        reason=reason,
    )
    notify_user(
        user=expense.created_by,
        expense=expense,
        event_type="EXPENSE_REJECTED",
        message=f'Your expense "{expense.title}" was rejected: {reason}',
        idempotency_key=f"activity:{activity.pk}",
    )
    return expense


@transaction.atomic
def submit_payment_request(*, expense_id, shop, actor, values):
    expense = Expense.objects.select_for_update().get(pk=expense_id, shop=shop)
    require_current_period_date(expense.expense_date, field="expense")
    require_current_period_date(values["payment_date"], field="payment_date")
    if expense.approval_status != Expense.ApprovalStatus.APPROVED:
        raise ValidationError({"expense": "Only approved expenses can be paid."})
    existing = ExpensePaymentRequest.objects.filter(
        shop=shop,
        client_id=values["client_id"],
    ).first()
    if existing is not None:
        if (
            existing.expense_id != expense.id
            or existing.amount_cents != values["amount_cents"]
            or existing.payment_date != values["payment_date"]
            or existing.reference != values.get("reference", "")
            or existing.notes != values.get("notes", "")
        ):
            raise ValidationError({"id": "This request ID is already in use."})
        return existing
    _validate_outstanding(expense, values["amount_cents"])
    request = ExpensePaymentRequest.objects.create(
        shop=shop,
        expense=expense,
        submitted_by=actor,
        **{key: value for key, value in values.items() if key != "client_id"},
        client_id=values["client_id"],
    )
    activity = record_activity(
        expense=expense,
        actor=actor,
        event_type=ExpenseActivity.EventType.PAYMENT_REQUESTED,
        payment_request=request,
        reason=request.notes,
    )
    notify_managers(
        shop=shop,
        expense=expense,
        event_type="PAYMENT_REQUEST",
        message=f'{actor.get_full_name() or actor.username} requested cash payment for "{expense.title}".',
        idempotency_key=f"activity:{activity.pk}",
    )
    return request


@transaction.atomic
def post_expense_payment(*, expense_id, shop, actor, values, carry_forward_id=None):
    expense = Expense.objects.select_for_update().get(pk=expense_id, shop=shop)
    today = timezone.localdate()
    require_current_period_date(values["payment_date"], field="payment_date")
    carry_forward = None
    if carry_forward_id is not None:
        ensure_current_carry_forwards(shop=shop, today=today)
        carry_forward = (
            ExpenseCarryForward.objects.select_for_update()
            .select_related("period")
            .filter(
                pk=carry_forward_id,
                expense=expense,
                period__shop=shop,
                period__year=today.year,
                period__month=today.month,
            )
            .first()
        )
        if carry_forward is None:
            raise ValidationError(
                {"carry_forward": "This carried-forward debt is not open this month."}
            )
    elif expense.expense_date < date(today.year, today.month, 1):
        raise ValidationError(
            {
                "expense": (
                    "This expense belongs to a closed month. Pay its current-month "
                    "carry-forward balance instead."
                )
            }
        )
    existing = ExpensePayment.objects.filter(
        shop=shop,
        client_id=values["client_id"],
    ).first()
    if existing is not None:
        if (
            existing.expense_id != expense.id
            or existing.amount_cents != values["amount_cents"]
            or existing.payment_date != values["payment_date"]
            or existing.method != values["method"]
            or existing.reference != values.get("reference", "")
            or existing.notes != values.get("notes", "")
            or existing.carry_forward_id != carry_forward_id
        ):
            raise ValidationError({"id": "This payment ID is already in use."})
        return existing
    if expense.approval_status != Expense.ApprovalStatus.APPROVED:
        raise ValidationError({"expense": "Only approved expenses can be paid."})
    if carry_forward is not None:
        outstanding = carry_forward_outstanding(carry_forward)
        if values["amount_cents"] > outstanding:
            raise ValidationError(
                {"amount_cents": "Payment exceeds the carried-forward balance."}
            )
    else:
        _validate_outstanding(expense, values["amount_cents"])
    cash_session = None
    if values["method"] == ExpensePayment.Method.CASH:
        cash_session = _open_cash_session(
            shop=shop,
            session_id=values.get("cash_session_id"),
            amount_cents=values["amount_cents"],
        )
    payment = ExpensePayment.objects.create(
        shop=shop,
        expense=expense,
        recorded_by=actor,
        payment_date=values["payment_date"],
        amount_cents=values["amount_cents"],
        method=values["method"],
        reference=values.get("reference", ""),
        notes=values.get("notes", ""),
        client_id=values["client_id"],
        provider_transaction_id=values.get("provider_transaction_id", ""),
        verification_status=ExpensePayment.VerificationStatus.MANUAL,
        carry_forward=carry_forward,
    )
    if cash_session:
        _create_cash_movement(
            shop=shop,
            session=cash_session,
            actor=actor,
            amount_cents=payment.amount_cents,
            movement_type=CashMovement.MovementType.EXPENSE_PAYMENT,
            expense_payment=payment,
            note=(
                f"Carry-forward payment: {expense.title}"
                + (f" · {payment.notes}" if payment.notes else "")
                if carry_forward is not None
                else payment.notes or f"Expense payment: {expense.title}"
            ),
        )
    record_activity(
        expense=expense,
        actor=actor,
        event_type=ExpenseActivity.EventType.PAYMENT_POSTED,
        payment=payment,
        reason=payment.notes,
    )
    return payment


@transaction.atomic
def review_payment_request(
    *,
    request_id,
    shop,
    actor,
    confirm,
    reason="",
    cash_session_id=None,
):
    request = ExpensePaymentRequest.objects.select_for_update().select_related(
        "expense"
    ).get(pk=request_id, shop=shop)
    if request.status != ExpensePaymentRequest.Status.PENDING:
        raise ValidationError({"status": "This payment request has already been reviewed."})
    expense = Expense.objects.select_for_update().get(
        pk=request.expense_id,
        shop=shop,
    )
    if not confirm:
        reason = reason.strip()
        if not reason:
            raise ValidationError({"reason": "A rejection reason is required."})
        request.status = ExpensePaymentRequest.Status.REJECTED
        request.review_reason = reason
        request.reviewed_by = actor
        request.reviewed_at = timezone.now()
        request.save(
            update_fields=[
                "status",
                "review_reason",
                "reviewed_by",
                "reviewed_at",
            ]
        )
        activity = record_activity(
            expense=expense,
            actor=actor,
            event_type=ExpenseActivity.EventType.PAYMENT_REQUEST_REJECTED,
            payment_request=request,
            reason=reason,
        )
        notify_user(
            user=request.submitted_by,
            expense=expense,
            event_type="PAYMENT_REQUEST_REJECTED",
            message=f'Your cash payment request for "{expense.title}" was rejected: {reason}',
            idempotency_key=f"activity:{activity.pk}",
        )
        return request
    if expense.approval_status != Expense.ApprovalStatus.APPROVED:
        raise ValidationError({"expense": "The expense is no longer approved."})
    today = timezone.localdate()
    carry_forward = None
    if expense.expense_date < date(today.year, today.month, 1):
        ensure_current_carry_forwards(shop=shop, today=today)
        carry_forward = ExpenseCarryForward.objects.select_for_update().filter(
            period__shop=shop,
            period__year=today.year,
            period__month=today.month,
            expense=expense,
        ).first()
        if carry_forward is None:
            raise ValidationError(
                {"expense": "There is no current-month carried-forward balance."}
            )
        if request.amount_cents > carry_forward_outstanding(carry_forward):
            raise ValidationError(
                {"amount_cents": "Payment exceeds the carried-forward balance."}
            )
    else:
        require_current_period_date(request.payment_date, field="payment_date")
        _validate_outstanding(expense, request.amount_cents)
    cash_session = _open_cash_session(
        shop=shop,
        session_id=cash_session_id,
        amount_cents=request.amount_cents,
    )
    payment = ExpensePayment.objects.create(
        shop=shop,
        expense=expense,
        recorded_by=actor,
        request=request,
        payment_date=today if carry_forward is not None else request.payment_date,
        amount_cents=request.amount_cents,
        method=ExpensePayment.Method.CASH,
        reference=request.reference,
        notes=request.notes,
        carry_forward=carry_forward,
    )
    _create_cash_movement(
        shop=shop,
        session=cash_session,
        actor=actor,
        amount_cents=payment.amount_cents,
        movement_type=CashMovement.MovementType.EXPENSE_PAYMENT,
        expense_payment=payment,
        note=payment.notes or f"Expense payment: {expense.title}",
    )
    request.status = ExpensePaymentRequest.Status.CONFIRMED
    request.reviewed_by = actor
    request.reviewed_at = timezone.now()
    request.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    activity = record_activity(
        expense=expense,
        actor=actor,
        event_type=ExpenseActivity.EventType.PAYMENT_POSTED,
        payment=payment,
        reason=payment.notes,
    )
    notify_user(
        user=request.submitted_by,
        expense=expense,
        event_type="PAYMENT_REQUEST_CONFIRMED",
        message=f'Your cash payment request for "{expense.title}" was confirmed.',
        idempotency_key=f"activity:{activity.pk}",
    )
    return request


@transaction.atomic
def reverse_expense_payment(
    *,
    payment_id,
    shop,
    actor,
    amount_cents,
    reason,
    client_id,
    cash_session_id=None,
):
    payment = (
        ExpensePayment.objects.select_for_update(of=("self",))
        .select_related("expense", "carry_forward__period")
        .get(pk=payment_id, shop=shop)
    )
    today = timezone.localdate()
    if payment.carry_forward_id is not None:
        payment_period = payment.carry_forward.period
        is_current_payment = (
            payment_period.year == today.year and payment_period.month == today.month
        )
    else:
        is_current_payment = (
            payment.payment_date.year == today.year
            and payment.payment_date.month == today.month
        )
    if not is_current_payment:
        raise ValidationError(
            {"payment": "Payments from a closed month cannot be reversed in history."}
        )
    reason = reason.strip()
    if not reason:
        raise ValidationError({"reason": "A reversal reason is required."})
    existing = ExpensePaymentReversal.objects.filter(
        payment=payment,
        client_id=client_id,
    ).first()
    if existing is not None:
        if existing.amount_cents != amount_cents or existing.reason != reason:
            raise ValidationError({"id": "This reversal ID is already in use."})
        return existing
    already_reversed = ExpensePaymentReversal.objects.filter(
        payment=payment
    ).aggregate(total=Sum("amount_cents"))["total"] or 0
    remaining = payment.amount_cents - already_reversed
    if amount_cents <= 0 or amount_cents > remaining:
        raise ValidationError(
            {"amount_cents": "Reversal amount exceeds the unreversed payment amount."}
        )
    cash_session = None
    if payment.method == ExpensePayment.Method.CASH:
        cash_session = _open_cash_session(
            shop=shop,
            session_id=cash_session_id,
            amount_cents=0,
            require_balance=False,
        )
    reversal = ExpensePaymentReversal.objects.create(
        payment=payment,
        client_id=client_id,
        amount_cents=amount_cents,
        reason=reason,
        reversed_by=actor,
    )
    if cash_session:
        _create_cash_movement(
            shop=shop,
            session=cash_session,
            actor=actor,
            amount_cents=amount_cents,
            movement_type=CashMovement.MovementType.EXPENSE_REVERSAL,
            expense_reversal=reversal,
            note=f"Reversal: {reason}",
        )
    record_activity(
        expense=payment.expense,
        actor=actor,
        event_type=ExpenseActivity.EventType.PAYMENT_REVERSED,
        payment=payment,
        reversal=reversal,
        reason=reason,
    )
    return reversal


@transaction.atomic
def generate_due_expenses(*, shop=None, on_date=None):
    today = on_date or timezone.localdate()
    schedules = RecurringExpense.objects.select_for_update().filter(
        is_active=True,
        next_generation_date__lte=today,
    )
    if shop is not None:
        schedules = schedules.filter(shop=shop)
    generated = 0
    for schedule in schedules.order_by("shop_id", "id"):
        while (
            schedule.next_generation_date <= today
            and (schedule.end_date is None or schedule.next_generation_date <= schedule.end_date)
        ):
            occurrence = schedule.next_generation_date
            category = ExpenseCategory.objects.filter(
                shop=schedule.shop,
                name=schedule.category,
                is_active=True,
            ).first()
            expense_date = max(
                occurrence,
                date(today.year, today.month, 1),
            )
            expense, created = Expense.objects.get_or_create(
                recurring_expense=schedule,
                recurrence_date=occurrence,
                defaults={
                    "shop": schedule.shop,
                    "created_by": schedule.created_by,
                    "title": schedule.title,
                    "category": schedule.category,
                    "category_record": category,
                    "description": schedule.description,
                    "supplier": schedule.supplier,
                    "amount_cents": schedule.amount_cents,
                    "expense_date": expense_date,
                    "due_date": (
                        occurrence + timedelta(days=schedule.due_days_after)
                        if schedule.due_days_after is not None
                        else None
                    ),
                    "approval_status": Expense.ApprovalStatus.PENDING_APPROVAL,
                    "created_at": timezone.now(),
                    "updated_at": timezone.now(),
                },
            )
            if created:
                generated += 1
                notify_managers(
                    shop=schedule.shop,
                    expense=expense,
                    event_type="RECURRING_EXPENSE",
                    message=f'Recurring expense "{expense.title}" is awaiting approval.',
                    idempotency_key=f"recurring:{schedule.pk}:{occurrence.isoformat()}",
                )
            schedule.next_generation_date = next_occurrence(
                occurrence,
                schedule.frequency,
            )
            if schedule.end_date and schedule.next_generation_date > schedule.end_date:
                schedule.is_active = False
                break
        schedule.save(update_fields=["next_generation_date", "is_active", "updated_at"])
    return generated


def next_occurrence(current, frequency):
    if frequency == RecurringExpense.Frequency.WEEKLY:
        return current + timedelta(days=7)
    months = {
        RecurringExpense.Frequency.MONTHLY: 1,
        RecurringExpense.Frequency.QUARTERLY: 3,
        RecurringExpense.Frequency.YEARLY: 12,
    }[frequency]
    month_index = current.year * 12 + current.month - 1 + months
    year, month = divmod(month_index, 12)
    month += 1
    day = min(current.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _validate_outstanding(expense, amount_cents):
    if amount_cents <= 0:
        raise ValidationError({"amount_cents": "Payment amount must be greater than zero."})
    outstanding = expense.amount_cents - net_paid_cents(expense)
    if amount_cents > outstanding:
        raise ValidationError(
            {"amount_cents": "Payment exceeds the expense's outstanding balance."}
        )


def _open_cash_session(*, shop, session_id, amount_cents, require_balance=True):
    if session_id is None:
        raise ValidationError(
            {"cash_session_id": "Select an open cash session for this cash movement."}
        )
    try:
        session = CashSession.objects.select_for_update().get(
            shop=shop,
            client_id=session_id,
            status=CashSession.Status.OPEN,
            deleted_at__isnull=True,
        )
    except CashSession.DoesNotExist as error:
        raise ValidationError(
            {"cash_session_id": "The selected cash session is not open in this shop."}
        ) from error
    if require_balance:
        balance = session.opening_float_cents
        for movement in CashMovement.objects.filter(
            cash_session=session,
            deleted_at__isnull=True,
        ):
            if movement.movement_type in (
                CashMovement.MovementType.CASH_SALE,
                CashMovement.MovementType.OWNER_CASH_IN,
                CashMovement.MovementType.OTHER_CASH_IN,
                CashMovement.MovementType.EXPENSE_REVERSAL,
            ):
                balance += movement.amount_cents
            else:
                balance -= movement.amount_cents
        if balance < amount_cents:
            raise ValidationError(
                {"cash_session_id": "The selected cash session has insufficient available cash."}
            )
    return session


def _create_cash_movement(
    *,
    shop,
    session,
    actor,
    amount_cents,
    movement_type,
    expense_payment=None,
    expense_reversal=None,
    note="",
):
    now = timezone.now()
    CashMovement.objects.create(
        shop=shop,
        client_id=uuid.uuid4(),
        cash_session=session,
        staff=session.staff,
        recorded_by=actor,
        expense_payment=expense_payment,
        expense_reversal=expense_reversal,
        movement_type=movement_type,
        amount_cents=amount_cents,
        note=note,
        created_at=now,
        updated_at=now,
    )
