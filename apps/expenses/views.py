from datetime import date, datetime, timedelta
import calendar
from pathlib import Path
import uuid

from django.core.files.uploadedfile import UploadedFile
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.http import FileResponse
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.permissions import (
    OWNER_MANAGER_ROLES,
    SHOP_ROLES,
    ShopRolePermission,
)
from apps.audit.services import record_event

from .models import (
    Expense,
    ExpenseActivity,
    ExpenseAttachment,
    ExpenseCarryForward,
    ExpenseCategory,
    ExpenseNotification,
    ExpensePeriod,
    ExpensePayment,
    ExpensePaymentRequest,
    ExpensePaymentReversal,
    RecurringExpense,
)
from .serializers import (
    ExpenseActivityOutputSerializer,
    ExpenseAttachmentOutputSerializer,
    ExpenseCategoryInputSerializer,
    ExpenseInputSerializer,
    ExpenseNotificationOutputSerializer,
    ExpensePaymentInputSerializer,
    ExpensePaymentOutputSerializer,
    ExpensePaymentRequestInputSerializer,
    ExpensePaymentRequestOutputSerializer,
    ExpensePaymentReviewSerializer,
    ExpensePaymentReversalInputSerializer,
    RecurringExpenseInputSerializer,
)
from .services import (
    approve_expense,
    carry_forward_outstanding,
    ensure_current_carry_forwards,
    ensure_expense_period,
    ensure_period_carry_forwards,
    generate_due_expenses,
    net_paid_cents,
    notify_managers,
    notify_user,
    payment_status,
    post_expense_payment,
    record_activity,
    reject_expense,
    reverse_expense_payment,
    require_current_period_date,
    review_payment_request,
    submit_payment_request,
)


class ExpenseView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"GET": SHOP_ROLES, "POST": SHOP_ROLES}

    def get(self, request):
        shop = self._shop(request)
        today = timezone.localdate()
        current_period = ensure_current_carry_forwards(shop=shop, today=today)
        generate_due_expenses(shop=shop, on_date=today)
        start_date = self._date(
            request.query_params.get("from"),
            today.replace(day=1),
        )
        end_date = self._date(request.query_params.get("to"), today)
        if start_date > end_date:
            raise ValidationError({"from": "Start date must not follow end date."})
        exact_month = (
            start_date == date(start_date.year, start_date.month, 1)
            and end_date.day == calendar.monthrange(end_date.year, end_date.month)[1]
            and (start_date.year, start_date.month)
            == (end_date.year, end_date.month)
        )
        is_current_month = (start_date.year, start_date.month) == (
            today.year,
            today.month,
        )
        is_closed = (start_date.year, start_date.month) < (today.year, today.month)
        as_of = end_date if is_closed else None
        period = None
        if exact_month and is_closed:
            period = self._snapshot_period(
                shop=shop,
                year=start_date.year,
                month=start_date.month,
            )
            report_data = period.report_snapshot
        else:
            report_data = self._build_report_data(
                shop=shop,
                start_date=start_date,
                end_date=end_date,
                today=today,
                as_of=as_of,
            )
            if is_current_month and start_date.day == 1:
                period = current_period
                report_data.update(self._period_data(period, is_current=True))
                report_data["carry_forward_debts"] = self._carry_forward_data(period)
                report_data["debt_summary"] = self._debt_summary(
                    report_data,
                    report_data["carry_forward_debts"],
                )
            elif exact_month:
                period = ensure_expense_period(shop=shop, today=end_date)
                report_data.update(self._period_data(period, is_current=False))
                report_data["carry_forward_debts"] = self._carry_forward_data(
                    period,
                    as_of=end_date,
                )
        if request.user.role not in OWNER_MANAGER_ROLES:
            report_data = dict(report_data)
            report_data["expenses"] = [
                expense
                for expense in report_data["expenses"]
                if not expense.get("is_carry_forward_payment")
            ]
            report_data.pop("carry_forward_debts", None)
            report_data.pop("debt_summary", None)
        return Response(self._paginate_report(report_data, request))

    @staticmethod
    def _period_data(period, *, is_current):
        return {
            "period": {
                "year": period.year,
                "month": period.month,
                "status": "open" if is_current else "closed",
                "is_current": is_current,
            }
        }

    @classmethod
    def _snapshot_period(cls, *, shop, year, month):
        period, _ = ExpensePeriod.objects.get_or_create(
            shop=shop,
            year=year,
            month=month,
            defaults={"closed_at": timezone.now()},
        )
        if period.report_snapshot is not None:
            return period
        period_start = date(year, month, 1)
        period_end = date(year, month, calendar.monthrange(year, month)[1])
        ensure_period_carry_forwards(shop=shop, period=period)
        snapshot = cls._build_report_data(
            shop=shop,
            start_date=period_start,
            end_date=period_end,
            today=period_end,
            as_of=period_end,
        )
        snapshot.update(cls._period_data(period, is_current=False))
        snapshot["carry_forward_debts"] = cls._carry_forward_data(
            period,
            as_of=period_end,
        )
        snapshot["debt_summary"] = cls._debt_summary(
            snapshot,
            snapshot["carry_forward_debts"],
        )
        period.closed_at = period.closed_at or timezone.now()
        period.report_snapshot = snapshot
        period.save(update_fields=["closed_at", "report_snapshot"])
        return period

    @staticmethod
    def _carry_forward_data(period, *, as_of=None):
        debts = []
        for debt in period.carry_forwards.select_related("expense").all():
            outstanding = carry_forward_outstanding(debt, as_of=as_of)
            debts.append(
                {
                    "id": str(debt.pk),
                    "expense_id": str(debt.expense_id),
                    "title": debt.expense.title,
                    "category": debt.expense.category,
                    "origin_year": debt.expense.expense_date.year,
                    "origin_month": debt.expense.expense_date.month,
                    "amount_cents": debt.amount_cents,
                    "paid_cents": debt.amount_cents - outstanding,
                    "outstanding_cents": outstanding,
                    "due_date": (
                        debt.expense.due_date.isoformat()
                        if debt.expense.due_date
                        else None
                    ),
                }
            )
        return debts

    @staticmethod
    def _debt_summary(report_data, carry_forwards):
        opening_carry_forward = sum(
            row["amount_cents"] for row in carry_forwards
        )
        paid_carry_forward = sum(row["paid_cents"] for row in carry_forwards)
        remaining_carry_forward = sum(
            row["outstanding_cents"] for row in carry_forwards
        )
        current_expense_debt = report_data["summary"]["total_outstanding_cents"]
        new_expenses = (
            report_data["total_cents"]
            - report_data["summary"].get("carry_forward_paid_cents", 0)
        )
        return {
            "opening_carried_debt_cents": opening_carry_forward,
            "new_expenses_cents": new_expenses,
            "paid_against_carried_debt_cents": paid_carry_forward,
            "remaining_carried_debt_cents": remaining_carry_forward,
            "remaining_current_expense_debt_cents": current_expense_debt,
            "ending_total_debt_cents": (
                remaining_carry_forward + current_expense_debt
            ),
        }

    @staticmethod
    def _build_report_data(*, shop, start_date, end_date, today, as_of=None):
        expenses_query = (
            Expense.objects.filter(
                shop=shop,
                expense_date__gte=start_date,
                expense_date__lte=end_date,
                deleted_at__isnull=True,
            )
            .select_related("created_by", "category_record", "approved_by")
            .prefetch_related(
                "payments__reversals",
                "activities",
                "payment_requests",
                "attachments",
            )
            .order_by("-expense_date", "-created_at")
        )
        report_expenses = list(expenses_query)
        pending_approval_count = sum(
            expense.approval_status == Expense.ApprovalStatus.PENDING_APPROVAL
            for expense in report_expenses
        )
        carry_forward_payments = list(
            ExpensePayment.objects.filter(
                shop=shop,
                carry_forward__period__shop=shop,
                carry_forward__period__year=F("payment_date__year"),
                carry_forward__period__month=F("payment_date__month"),
                payment_date__gte=start_date,
                payment_date__lte=end_date,
            )
            .select_related("expense", "carry_forward")
            .prefetch_related("reversals")
            .order_by("payment_date", "created_at")
        )
        approved = [
            expense
            for expense in report_expenses
            if expense.approval_status == Expense.ApprovalStatus.APPROVED
        ]
        weekly_start = max(start_date, min(end_date, today) - timedelta(days=6))
        weekly = [
            expense
            for expense in approved
            if weekly_start <= expense.expense_date <= min(end_date, today)
        ]
        category_totals = {}
        for expense in approved:
            row = category_totals.setdefault(
                expense.category,
                {"category": expense.category, "amount_cents": 0, "count": 0},
            )
            row["amount_cents"] += expense.amount_cents
            row["count"] += 1
        metrics = [
            payment_status(expense, on_date=today, as_of=as_of)
            for expense in approved
        ]
        total_paid = sum(metric["total_paid_cents"] for metric in metrics)
        total_outstanding = sum(metric["outstanding_cents"] for metric in metrics)
        daily = {}
        for expense in approved:
            daily[expense.expense_date] = (
                daily.get(expense.expense_date, 0) + expense.amount_cents
            )
        carry_forward_paid_by_debt = {}
        carry_forward_paid_by_date = {}
        carry_forward_activity = {}
        weekly_carry_forward_paid = 0
        week_end = min(end_date, today)
        for payment in carry_forward_payments:
            payment_day = payment.payment_date
            reversal_cents = 0
            for reversal in payment.reversals.all():
                reversal_day = timezone.localtime(reversal.created_at).date()
                if start_date <= reversal_day <= end_date and (
                    as_of is None or reversal_day <= as_of
                ):
                    reversal_cents += reversal.amount_cents
                    carry_forward_paid_by_date[reversal_day] = (
                        carry_forward_paid_by_date.get(reversal_day, 0)
                        - reversal.amount_cents
                    )
                    if weekly_start <= reversal_day <= week_end:
                        weekly_carry_forward_paid -= reversal.amount_cents
            carry_forward_paid_by_date[payment_day] = (
                carry_forward_paid_by_date.get(payment_day, 0)
                + payment.amount_cents
            )
            net_payment = payment.amount_cents - reversal_cents
            debt_id = payment.carry_forward_id
            debt_summary = carry_forward_paid_by_debt.setdefault(
                debt_id,
                {
                    "carry_forward_id": str(debt_id),
                    "expense_id": str(payment.expense_id),
                    "title": payment.expense.title,
                    "category": payment.expense.category,
                    "origin_year": payment.expense.expense_date.year,
                    "origin_month": payment.expense.expense_date.month,
                    "paid_cents": 0,
                    "payment_date": payment_day,
                },
            )
            debt_summary["paid_cents"] += net_payment
            debt_summary["payment_date"] = max(
                debt_summary["payment_date"],
                payment_day,
            )
            if weekly_start <= payment_day <= week_end:
                weekly_carry_forward_paid += payment.amount_cents
            activity = carry_forward_activity.setdefault(
                debt_id,
                {"payment_date": payment_day, "created_at": payment.created_at},
            )
            if (payment_day, payment.created_at) > (
                activity["payment_date"],
                activity["created_at"],
            ):
                activity["payment_date"] = payment_day
                activity["created_at"] = payment.created_at
        for day, amount in carry_forward_paid_by_date.items():
            daily[day] = daily.get(day, 0) + amount
        for debt_id, debt_summary in carry_forward_paid_by_debt.items():
            amount_cents = debt_summary["paid_cents"]
            if amount_cents <= 0:
                continue
            row = category_totals.setdefault(
                "Carried forward",
                {
                    "category": "Carried forward",
                    "amount_cents": 0,
                    "count": 0,
                },
            )
            row["amount_cents"] += amount_cents
            row["count"] += 1
            activity = carry_forward_activity[debt_id]
            report_expenses.append(
                {
                    "id": f"carry-forward-{debt_id}",
                    "source_expense_id": debt_summary["expense_id"],
                    "carry_forward_id": debt_summary["carry_forward_id"],
                    "is_carry_forward_payment": True,
                    "origin_year": debt_summary["origin_year"],
                    "origin_month": debt_summary["origin_month"],
                    "title": debt_summary["title"],
                    "category": debt_summary["category"],
                    "description": "Payment against a carried-forward expense.",
                    "supplier": "",
                    "amount_cents": amount_cents,
                    "payment_method": None,
                    "expense_date": activity["payment_date"].isoformat(),
                    "due_date": None,
                    "approval_status": Expense.ApprovalStatus.APPROVED,
                    "payment_status": "PAID",
                    "total_paid_cents": amount_cents,
                    "outstanding_cents": 0,
                    "overdue": False,
                    "created_by": None,
                    "approved_at": None,
                    "created_at": activity["created_at"].isoformat(),
                    "payments": [],
                    "payment_requests": [],
                    "activity": [],
                    "attachments": [],
                }
            )
        report_expenses.sort(
            key=lambda expense: (
                expense["expense_date"]
                if isinstance(expense, dict)
                else expense.expense_date.isoformat(),
                expense["created_at"]
                if isinstance(expense, dict)
                else expense.created_at.isoformat(),
            ),
            reverse=True,
        )
        carry_forward_paid = sum(
            max(row["paid_cents"], 0)
            for row in carry_forward_paid_by_debt.values()
        )
        current_approved_total = sum(expense.amount_cents for expense in approved)
        summary = {
            "total_approved_expenses_cents": (
                current_approved_total + carry_forward_paid
            ),
            "carry_forward_paid_cents": carry_forward_paid,
            "total_paid_cents": total_paid + carry_forward_paid,
            "total_outstanding_cents": total_outstanding,
            "unpaid_count": sum(
                metric["payment_status"] == "UNPAID" for metric in metrics
            ),
            "partially_paid_count": sum(
                metric["payment_status"] == "PARTIALLY_PAID" for metric in metrics
            ),
            "overdue_count": sum(metric["overdue"] for metric in metrics),
            "pending_approval_count": pending_approval_count,
            "total_expense_transactions": len(report_expenses),
        }
        return {
            "from": start_date.isoformat(),
            "to": end_date.isoformat(),
            "total_cents": summary["total_approved_expenses_cents"],
            "weekly_total_cents": sum(
                expense.amount_cents for expense in weekly
            ) + weekly_carry_forward_paid,
            "expense_count": len(approved)
            + sum(
                row["paid_cents"] > 0
                for row in carry_forward_paid_by_debt.values()
            ),
            "categories": sorted(
                category_totals.values(),
                key=lambda row: (-row["amount_cents"], row["category"]),
            ),
            "daily_totals": [
                {"date": day.isoformat(), "amount_cents": amount}
                for day, amount in sorted(daily.items())
            ],
            "summary": summary,
            "expenses": [
                (
                    expense
                    if isinstance(expense, dict)
                    else ExpenseView._serialize_expense(expense, as_of=as_of)
                )
                for expense in report_expenses
            ],
        }

    @staticmethod
    def _paginate_report(report_data, request):
        data = dict(report_data)
        expenses = list(report_data["expenses"])
        if request.query_params.get("history") == "true":
            search = request.query_params.get("search", "").strip().lower()
            if search:
                expenses = [
                    expense
                    for expense in expenses
                    if any(
                        search in str(expense.get(field, "")).lower()
                        for field in ("title", "category", "description", "supplier")
                    )
                ]
            try:
                page_number = int(request.query_params.get("page", "1"))
                page_size = int(request.query_params.get("page_size", "30"))
            except ValueError as error:
                raise ValidationError(
                    {"page": "Page and page_size must be positive integers."}
                ) from error
            if page_number < 1 or not 1 <= page_size <= 100:
                raise ValidationError(
                    {"page_size": "Page must be positive and page_size must be 1 to 100."}
                )
            count = len(expenses)
            page_count = max(1, (count + page_size - 1) // page_size)
            page_number = min(page_number, page_count)
            start = (page_number - 1) * page_size
            data["expenses"] = expenses[start : start + page_size]
            data["pagination"] = {
                "count": count,
                "page": page_number,
                "page_size": page_size,
                "has_next": page_number < page_count,
                "has_previous": page_number > 1,
            }
        else:
            data["expenses"] = expenses[:100]
            data.pop("pagination", None)
        return data

    @transaction.atomic
    def post(self, request):
        shop = self._shop(request)
        today = timezone.localdate()
        ensure_current_carry_forwards(shop=shop, today=today)
        serializer = ExpenseInputSerializer(
            data=request.data,
            context={"shop": shop},
        )
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        require_current_period_date(
            values.get("expense_date", today),
            field="expense_date",
            today=today,
        )
        is_manager = request.user.role in OWNER_MANAGER_ROLES
        save_as_draft = values.pop("save_as_draft", False)
        if is_manager and not save_as_draft and not values.pop("self_authorized", False):
            raise ValidationError(
                {
                    "self_authorized": (
                        "Confirm that you authorize this expense before submitting."
                    )
                }
            )
        values.pop("self_authorized", None)
        if save_as_draft and values.get("payment_method") is not None:
            values.pop("payment_method")
        now = timezone.now()
        expense = Expense.objects.create(
            shop=shop,
            created_by=request.user,
            created_at=now,
            updated_at=now,
            approval_status=(
                Expense.ApprovalStatus.DRAFT
                if save_as_draft
                else (
                    Expense.ApprovalStatus.APPROVED
                    if is_manager
                    else Expense.ApprovalStatus.PENDING_APPROVAL
                )
            ),
            approved_by=request.user if is_manager and not save_as_draft else None,
            approved_at=now if is_manager and not save_as_draft else None,
            **values,
        )
        record_event(
            shop=shop,
            actor=request.user,
            event_type="expense.created",
            entity_type="expenses",
            entity_client_id=expense.id,
            metadata={
                "category": expense.category,
                "amount_cents": expense.amount_cents,
                "approval_status": expense.approval_status,
            },
        )
        if save_as_draft:
            record_activity(
                expense=expense,
                actor=request.user,
                event_type=ExpenseActivity.EventType.DRAFT_SAVED,
            )
        elif is_manager:
            record_activity(
                expense=expense,
                actor=request.user,
                event_type=ExpenseActivity.EventType.SELF_AUTHORIZED,
            )
        else:
            notify_managers(
                shop=shop,
                expense=expense,
                event_type="EXPENSE_PENDING_APPROVAL",
                message=f'Cashier submitted expense "{expense.title}" for approval.',
                idempotency_key=f"expense:{expense.pk}:created",
            )
        return Response(
            self._serialize_expense(expense),
            status=status.HTTP_201_CREATED,
        )

    @staticmethod
    def _serialize_expense(expense, *, as_of=None):
        status_data = payment_status(expense, on_date=as_of, as_of=as_of)
        payments = expense.payments.all()
        payment_requests = expense.payment_requests.all()
        activities = expense.activities.all()
        attachments = expense.attachments.all()
        if as_of is not None:
            payments = payments.filter(payment_date__lte=as_of)
            payment_requests = payment_requests.filter(submitted_at__date__lte=as_of)
            activities = activities.filter(created_at__date__lte=as_of)
            attachments = attachments.filter(created_at__date__lte=as_of)
        return {
            "id": str(expense.id),
            "source_expense_id": (
                str(expense.source_expense_id) if expense.source_expense_id else None
            ),
            "title": expense.title,
            "category": expense.category,
            "category_id": expense.category_record_id,
            "description": expense.description,
            "supplier": expense.supplier,
            "amount_cents": expense.amount_cents,
            "payment_method": expense.payment_method,
            "expense_date": expense.expense_date.isoformat(),
            "due_date": expense.due_date.isoformat() if expense.due_date else None,
            "approval_status": expense.approval_status,
            **status_data,
            "created_by": (
                expense.created_by.get_full_name() or expense.created_by.username
                if expense.created_by
                else None
            ),
            "approved_at": (
                expense.approved_at.isoformat() if expense.approved_at else None
            ),
            "created_at": expense.created_at.isoformat(),
            "payments": ExpensePaymentOutputSerializer(
                payments,
                many=True,
                context={"as_of": as_of},
            ).data,
            "payment_requests": ExpensePaymentRequestOutputSerializer(
                payment_requests,
                many=True,
            ).data,
            "activity": ExpenseActivityOutputSerializer(
                activities,
                many=True,
            ).data,
            "attachments": ExpenseAttachmentOutputSerializer(
                attachments,
                many=True,
            ).data,
        }

    @staticmethod
    def _shop(request):
        shop = request.user.shop
        if shop is None or not shop.is_active:
            raise NotFound("No active shop is attached to this account.")
        return shop

    @staticmethod
    def _date(value, default):
        if value is None:
            return default
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError as error:
            raise ValidationError(
                {"date": "Use YYYY-MM-DD for expense dates."}
            ) from error


class ExpenseDetailView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"GET": SHOP_ROLES, "PATCH": SHOP_ROLES}

    def get(self, request, expense_id):
        expense = self._expense(request, expense_id)
        today = timezone.localdate()
        if expense.expense_date < date(today.year, today.month, 1):
            period = ExpenseView._snapshot_period(
                shop=expense.shop,
                year=expense.expense_date.year,
                month=expense.expense_date.month,
            )
            snapshot = next(
                (
                    row
                    for row in period.report_snapshot["expenses"]
                    if row["id"] == str(expense.pk)
                ),
                None,
            )
            if snapshot is not None:
                return Response(snapshot)
        return Response(ExpenseView._serialize_expense(expense))

    @transaction.atomic
    def patch(self, request, expense_id):
        shop = ExpenseView._shop(request)
        expense = Expense.objects.select_for_update().filter(
            shop=shop,
            pk=expense_id,
            deleted_at__isnull=True,
        ).first()
        if expense is None:
            raise NotFound("Expense not found.")
        today = timezone.localdate()
        require_current_period_date(
            expense.expense_date,
            field="expense",
            today=today,
        )
        is_manager = request.user.role in OWNER_MANAGER_ROLES
        if not is_manager and (
            expense.created_by_id != request.user.pk
            or expense.approval_status != Expense.ApprovalStatus.DRAFT
        ):
            raise PermissionDenied("You may only edit your own draft expense.")
        if expense.approval_status in (
            Expense.ApprovalStatus.CANCELLED,
            Expense.ApprovalStatus.REJECTED,
        ):
            raise ValidationError(
                {"status": "Use the resubmit action for a rejected expense."}
            )
        serializer = ExpenseInputSerializer(
            data=request.data,
            partial=True,
            context={"shop": shop},
        )
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        if "expense_date" in values:
            require_current_period_date(
                values["expense_date"],
                field="expense_date",
                today=today,
            )
        values.pop("save_as_draft", None)
        values.pop("self_authorized", None)
        category_record = values.pop("category_record", None)
        material_fields = {
            "amount_cents",
            "category",
            "category_record",
            "expense_date",
            "due_date",
            "supplier",
        }
        before_after = {}
        if category_record is not None:
            if expense.category != category_record.name:
                before_after["category"] = {
                    "before": expense.category,
                    "after": category_record.name,
                }
            expense.category = category_record.name
            expense.category_record = category_record
            values.pop("category", None)
        for field, value in values.items():
            if field == "payment_method":
                continue
            old_value = getattr(expense, field)
            if old_value != value:
                before_after[field] = {
                    "before": _json_value(old_value),
                    "after": _json_value(value),
                }
                setattr(expense, field, value)
        changed_material = bool(material_fields.intersection(before_after))
        if (
            changed_material
            and expense.amount_cents < net_paid_cents(expense)
        ):
            raise ValidationError(
                {"amount_cents": "Reverse excess payments before reducing this amount."}
            )
        expense.updated_at = timezone.now()
        if changed_material and expense.approval_status == Expense.ApprovalStatus.APPROVED:
            expense.approval_status = Expense.ApprovalStatus.PENDING_APPROVAL
            expense.approved_by = None
            expense.approved_at = None
        expense.save()
        if changed_material and before_after:
            activity = record_activity(
                expense=expense,
                actor=request.user,
                event_type=ExpenseActivity.EventType.MATERIAL_EDIT,
                before_after=before_after,
            )
            notify_managers(
                shop=shop,
                expense=expense,
                event_type="EXPENSE_REQUIRES_REAPPROVAL",
                message=f'Expense "{expense.title}" was materially changed and requires approval.',
                idempotency_key=f"activity:{activity.pk}",
            )
        return Response(ExpenseView._serialize_expense(expense))

    @staticmethod
    def _expense(request, expense_id):
        try:
            return Expense.objects.prefetch_related(
                "payments__reversals",
                "payment_requests",
                "activities",
                "attachments",
            ).get(
                shop=ExpenseView._shop(request),
                pk=expense_id,
                deleted_at__isnull=True,
            )
        except Expense.DoesNotExist as error:
            raise NotFound("Expense not found.") from error


class ExpenseCancelView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": SHOP_ROLES}

    @transaction.atomic
    def post(self, request, expense_id):
        shop = ExpenseView._shop(request)
        expense = Expense.objects.select_for_update().filter(
            shop=shop,
            pk=expense_id,
            deleted_at__isnull=True,
        ).first()
        if expense is None:
            raise NotFound("Expense not found.")
        require_current_period_date(expense.expense_date, field="expense")
        is_manager = request.user.role in OWNER_MANAGER_ROLES
        if not is_manager and expense.created_by_id != request.user.pk:
            raise PermissionDenied("You may only cancel your own expense.")
        if expense.approval_status not in {
            Expense.ApprovalStatus.DRAFT,
            Expense.ApprovalStatus.PENDING_APPROVAL,
            Expense.ApprovalStatus.APPROVED,
        }:
            raise ValidationError(
                {"status": "This expense can no longer be cancelled."}
            )
        if not is_manager and expense.approval_status == Expense.ApprovalStatus.APPROVED:
            raise PermissionDenied(
                "Only a manager can cancel an approved expense."
            )
        if net_paid_cents(expense) > 0:
            raise ValidationError(
                {"status": "Reverse all payments before cancelling this expense."}
            )
        reason = request.data.get("reason", "")
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError({"reason": "A cancellation reason is required."})
        expense.approval_status = Expense.ApprovalStatus.CANCELLED
        expense.updated_at = timezone.now()
        expense.save(update_fields=["approval_status", "updated_at"])
        activity = record_activity(
            expense=expense,
            actor=request.user,
            event_type=ExpenseActivity.EventType.CANCELLED,
            reason=reason.strip(),
        )
        if expense.created_by_id != request.user.pk:
            notify_user(
                user=expense.created_by,
                expense=expense,
                event_type="EXPENSE_CANCELLED",
                message=f'Your expense "{expense.title}" was cancelled.',
                idempotency_key=f"activity:{activity.pk}",
            )
        return Response(ExpenseView._serialize_expense(expense))


class ExpenseDraftSubmitView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": SHOP_ROLES}

    @transaction.atomic
    def post(self, request, expense_id):
        shop = ExpenseView._shop(request)
        expense = Expense.objects.select_for_update().filter(
            shop=shop,
            pk=expense_id,
            deleted_at__isnull=True,
        ).first()
        if expense is None:
            raise NotFound("Expense not found.")
        require_current_period_date(expense.expense_date, field="expense")
        if expense.approval_status != Expense.ApprovalStatus.DRAFT:
            raise ValidationError({"status": "Only drafts can be submitted."})
        is_manager = request.user.role in OWNER_MANAGER_ROLES
        if not is_manager and expense.created_by_id != request.user.pk:
            raise PermissionDenied("You may only submit your own draft.")
        if is_manager and request.data.get("self_authorized") is not True:
            raise ValidationError(
                {"self_authorized": "Explicit authorization is required to submit."}
            )
        now = timezone.now()
        expense.approval_status = (
            Expense.ApprovalStatus.APPROVED
            if is_manager
            else Expense.ApprovalStatus.PENDING_APPROVAL
        )
        expense.approved_by = request.user if is_manager else None
        expense.approved_at = now if is_manager else None
        expense.updated_at = now
        expense.save(
            update_fields=[
                "approval_status",
                "approved_by",
                "approved_at",
                "updated_at",
            ]
        )
        activity = record_activity(
            expense=expense,
            actor=request.user,
            event_type=ExpenseActivity.EventType.DRAFT_SUBMITTED,
        )
        if is_manager:
            record_activity(
                expense=expense,
                actor=request.user,
                event_type=ExpenseActivity.EventType.SELF_AUTHORIZED,
            )
        else:
            notify_managers(
                shop=shop,
                expense=expense,
                event_type="EXPENSE_PENDING_APPROVAL",
                message=f'Cashier submitted expense "{expense.title}" for approval.',
                idempotency_key=f"activity:{activity.pk}",
            )
        return Response(ExpenseView._serialize_expense(expense))


class ExpenseAttachmentCollectionView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": SHOP_ROLES}
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, expense_id):
        expense = ExpenseDetailView._expense(request, expense_id)
        require_current_period_date(expense.expense_date, field="expense")
        upload = request.FILES.get("file")
        if not isinstance(upload, UploadedFile):
            raise ValidationError({"file": "Choose an image receipt to upload."})
        if upload.size > 10 * 1024 * 1024:
            raise ValidationError({"file": "Image receipts must be 10 MB or smaller."})
        content_type = _image_content_type(upload)
        if content_type is None:
            raise ValidationError(
                {"file": "Upload a valid JPEG, PNG, or WebP image."}
            )
        filename = Path(upload.name.replace("\\", "/")).name[:180]
        attachment = ExpenseAttachment.objects.create(
            expense=expense,
            file=upload,
            original_filename=filename or "receipt",
            content_type=content_type,
            file_size=upload.size,
            uploaded_by=request.user,
        )
        record_activity(
            expense=expense,
            actor=request.user,
            event_type=ExpenseActivity.EventType.ATTACHMENT_ADDED,
            reason=attachment.original_filename,
        )
        return Response(
            ExpenseAttachmentOutputSerializer(attachment).data,
            status=status.HTTP_201_CREATED,
        )


class ExpenseAttachmentDetailView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"GET": SHOP_ROLES, "DELETE": SHOP_ROLES}

    def get(self, request, expense_id, attachment_id):
        expense = ExpenseDetailView._expense(request, expense_id)
        attachment = self._attachment(expense, attachment_id)
        try:
            attachment.file.open("rb")
        except OSError as error:
            raise NotFound("Expense receipt file is unavailable.") from error
        return FileResponse(
            attachment.file,
            as_attachment=True,
            filename=attachment.original_filename,
            content_type=attachment.content_type,
        )

    def delete(self, request, expense_id, attachment_id):
        expense = ExpenseDetailView._expense(request, expense_id)
        require_current_period_date(expense.expense_date, field="expense")
        attachment = self._attachment(expense, attachment_id)
        is_manager = request.user.role in OWNER_MANAGER_ROLES
        if not is_manager and attachment.uploaded_by_id != request.user.pk:
            raise PermissionDenied("You may only remove a receipt you uploaded.")
        filename = attachment.original_filename
        with transaction.atomic():
            record_activity(
                expense=expense,
                actor=request.user,
                event_type=ExpenseActivity.EventType.ATTACHMENT_REMOVED,
                reason=filename,
            )
            attachment.delete()
            transaction.on_commit(lambda: attachment.file.delete(save=False))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @staticmethod
    def _attachment(expense, attachment_id):
        try:
            return expense.attachments.get(pk=attachment_id)
        except ExpenseAttachment.DoesNotExist as error:
            raise NotFound("Expense receipt not found.") from error


def _image_content_type(upload):
    header = upload.read(12)
    upload.seek(0)
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return None


class ExpenseReviewView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": OWNER_MANAGER_ROLES}

    def post(self, request, expense_id, action):
        shop = ExpenseView._shop(request)
        expense = Expense.objects.filter(shop=shop, pk=expense_id).first()
        if expense is None:
            raise NotFound("Expense not found.")
        today = timezone.localdate()
        if expense.expense_date < date(today.year, today.month, 1):
            ExpenseView._snapshot_period(
                shop=shop,
                year=expense.expense_date.year,
                month=expense.expense_date.month,
            )
        if action == "approve":
            expense = approve_expense(
                expense_id=expense_id,
                shop=shop,
                actor=request.user,
            )
        elif action == "reject":
            reason = request.data.get("reason", "")
            if not isinstance(reason, str):
                raise ValidationError({"reason": "Enter a rejection reason."})
            expense = reject_expense(
                expense_id=expense_id,
                shop=shop,
                actor=request.user,
                reason=reason,
            )
        else:
            raise NotFound("Unknown expense action.")
        return Response(ExpenseView._serialize_expense(expense))


class ExpenseResubmitView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": {User.Role.CASHIER}}

    @transaction.atomic
    def post(self, request, expense_id):
        shop = ExpenseView._shop(request)
        expense = Expense.objects.select_for_update().filter(
            pk=expense_id,
            shop=shop,
            created_by=request.user,
        ).first()
        if expense is None:
            raise NotFound("Expense not found.")
        require_current_period_date(expense.expense_date, field="expense")
        if expense.approval_status != Expense.ApprovalStatus.REJECTED:
            raise ValidationError({"status": "Only rejected expenses can be resubmitted."})
        serializer = ExpenseInputSerializer(
            data=request.data,
            partial=True,
            context={"shop": shop},
        )
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        values.pop("save_as_draft", None)
        values.pop("self_authorized", None)
        category_record = values.pop("category_record", None)
        if category_record is not None:
            values["category"] = category_record.name
            expense.category_record = category_record
        for field, value in values.items():
            if field != "payment_method":
                setattr(expense, field, value)
        expense.approval_status = Expense.ApprovalStatus.PENDING_APPROVAL
        expense.approved_by = None
        expense.approved_at = None
        expense.updated_at = timezone.now()
        expense.save()
        activity = record_activity(
            expense=expense,
            actor=request.user,
            event_type=ExpenseActivity.EventType.RESUBMITTED,
            before_after={
                key: _json_value(value)
                for key, value in values.items()
                if key != "self_authorized"
            },
        )
        notify_managers(
            shop=shop,
            expense=expense,
            event_type="EXPENSE_RESUBMITTED",
            message=f'Expense "{expense.title}" was resubmitted for approval.',
            idempotency_key=f"activity:{activity.pk}",
        )
        return Response(ExpenseView._serialize_expense(expense))


class ExpensePaymentView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": OWNER_MANAGER_ROLES}

    def post(self, request, expense_id):
        serializer = ExpensePaymentInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        try:
            payment = post_expense_payment(
                expense_id=expense_id,
                shop=ExpenseView._shop(request),
                actor=request.user,
                values=values,
            )
        except IntegrityError as error:
            raise ValidationError(
                {"reference": "This payment or M-Pesa reference is already recorded."}
            ) from error
        return Response(
            ExpensePaymentOutputSerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )


class ExpenseCarryForwardPaymentView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": OWNER_MANAGER_ROLES}

    def post(self, request, carry_forward_id):
        shop = ExpenseView._shop(request)
        today = timezone.localdate()
        period = ensure_current_carry_forwards(shop=shop, today=today)
        carry_forward = ExpenseCarryForward.objects.filter(
            pk=carry_forward_id,
            period=period,
        ).select_related("expense").first()
        if carry_forward is None:
            raise NotFound("This carried-forward debt is not open this month.")
        if carry_forward_outstanding(carry_forward) <= 0:
            raise ValidationError({"carry_forward": "This debt is already settled."})
        serializer = ExpensePaymentInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            payment = post_expense_payment(
                expense_id=carry_forward.expense_id,
                carry_forward_id=carry_forward.pk,
                shop=shop,
                actor=request.user,
                values=serializer.validated_data,
            )
        except IntegrityError as error:
            raise ValidationError(
                {"reference": "This payment or M-Pesa reference is already recorded."}
            ) from error
        return Response(
            ExpensePaymentOutputSerializer(payment).data,
            status=status.HTTP_201_CREATED,
        )


class ExpensePaymentRequestView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": {User.Role.CASHIER}}

    def post(self, request, expense_id):
        serializer = ExpensePaymentRequestInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        payment_request = submit_payment_request(
            expense_id=expense_id,
            shop=ExpenseView._shop(request),
            actor=request.user,
            values=serializer.validated_data,
        )
        return Response(
            ExpensePaymentRequestOutputSerializer(payment_request).data,
            status=status.HTTP_201_CREATED,
        )


class ExpensePaymentRequestReviewView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": OWNER_MANAGER_ROLES}

    def post(self, request, request_id, action):
        if action not in {"confirm", "reject"}:
            raise NotFound("Unknown payment request action.")
        shop = ExpenseView._shop(request)
        payment_request = (
            ExpensePaymentRequest.objects.filter(shop=shop, pk=request_id)
            .select_related("expense")
            .first()
        )
        today = timezone.localdate()
        if (
            payment_request is not None
            and payment_request.expense.expense_date
            < date(today.year, today.month, 1)
        ):
            expense_date = payment_request.expense.expense_date
            ExpenseView._snapshot_period(
                shop=shop,
                year=expense_date.year,
                month=expense_date.month,
            )
        serializer = ExpensePaymentReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        payment_request = review_payment_request(
            request_id=request_id,
            shop=shop,
            actor=request.user,
            confirm=action == "confirm",
            reason=values.get("reason", ""),
            cash_session_id=values.get("cash_session_id"),
        )
        return Response(ExpensePaymentRequestOutputSerializer(payment_request).data)


class ExpensePaymentReversalView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": OWNER_MANAGER_ROLES}

    def post(self, request, payment_id):
        serializer = ExpensePaymentReversalInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reversal = reverse_expense_payment(
            payment_id=payment_id,
            shop=ExpenseView._shop(request),
            actor=request.user,
            **serializer.validated_data,
        )
        return Response(
            {
                "id": str(reversal.id),
                "client_id": str(reversal.client_id),
                "payment_id": str(reversal.payment_id),
                "amount_cents": reversal.amount_cents,
                "reason": reversal.reason,
                "cash_movement": _serialize_reversal_cash_movement(reversal),
                "created_at": reversal.created_at.isoformat(),
            },
            status=status.HTTP_201_CREATED,
        )


class ExpenseCategoryView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"GET": SHOP_ROLES, "POST": OWNER_MANAGER_ROLES}

    def get(self, request):
        shop = ExpenseView._shop(request)
        if not ExpenseCategory.objects.filter(shop=shop).exists():
            with transaction.atomic():
                for name in ("Rent", "Utilities", "Transport", "Packaging", "Other"):
                    ExpenseCategory.objects.get_or_create(shop=shop, name=name)
        categories = ExpenseCategory.objects.filter(shop=shop)
        if request.query_params.get("all") != "true":
            categories = categories.filter(is_active=True)
        return Response({
            "categories": [
                {
                    "id": category.pk,
                    "name": category.name,
                    "description": category.description,
                    "is_active": category.is_active,
                    "created_at": category.created_at.isoformat(),
                }
                for category in categories
            ]
        })

    def post(self, request):
        serializer = ExpenseCategoryInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            category = ExpenseCategory.objects.create(
                shop=ExpenseView._shop(request),
                **serializer.validated_data,
            )
        except IntegrityError as error:
            raise ValidationError({"name": "This category already exists."}) from error
        return Response(
            {
                "id": category.pk,
                "name": category.name,
                "description": category.description,
                "is_active": category.is_active,
                "created_at": category.created_at.isoformat(),
            },
            status=status.HTTP_201_CREATED,
        )


class ExpenseCategoryDetailView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"PATCH": OWNER_MANAGER_ROLES}

    def patch(self, request, category_id):
        shop = ExpenseView._shop(request)
        try:
            category = ExpenseCategory.objects.get(shop=shop, pk=category_id)
        except ExpenseCategory.DoesNotExist as error:
            raise NotFound("Expense category not found.") from error
        serializer = ExpenseCategoryInputSerializer(
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        for field, value in serializer.validated_data.items():
            setattr(category, field, value)
        try:
            category.save()
        except IntegrityError as error:
            raise ValidationError({"name": "This category already exists."}) from error
        return Response(
            {
                "id": category.pk,
                "name": category.name,
                "description": category.description,
                "is_active": category.is_active,
                "created_at": category.created_at.isoformat(),
            }
        )


class RecurringExpenseView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"GET": OWNER_MANAGER_ROLES, "POST": OWNER_MANAGER_ROLES}

    def get(self, request):
        shop = ExpenseView._shop(request)
        generate_due_expenses(shop=shop)
        schedules = RecurringExpense.objects.filter(shop=shop)
        return Response(
            {"recurring_expenses": [self._serialize(row) for row in schedules]}
        )

    @transaction.atomic
    def post(self, request):
        serializer = RecurringExpenseInputSerializer(
            data=request.data,
            context={"shop": ExpenseView._shop(request)},
        )
        serializer.is_valid(raise_exception=True)
        schedule = RecurringExpense.objects.create(
            shop=ExpenseView._shop(request),
            created_by=request.user,
            **serializer.validated_data,
        )
        generate_due_expenses(shop=schedule.shop)
        return Response(
            self._serialize(schedule),
            status=status.HTTP_201_CREATED,
        )

    @staticmethod
    def _serialize(schedule):
        return {
            "id": schedule.pk,
            "title": schedule.title,
            "category": schedule.category,
            "description": schedule.description,
            "supplier": schedule.supplier,
            "amount_cents": schedule.amount_cents,
            "frequency": schedule.frequency,
            "start_date": schedule.start_date.isoformat(),
            "end_date": schedule.end_date.isoformat() if schedule.end_date else None,
            "next_generation_date": schedule.next_generation_date.isoformat(),
            "due_days_after": schedule.due_days_after,
            "is_active": schedule.is_active,
        }


class RecurringExpenseDetailView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"PATCH": OWNER_MANAGER_ROLES}

    def patch(self, request, schedule_id):
        shop = ExpenseView._shop(request)
        try:
            schedule = RecurringExpense.objects.get(shop=shop, pk=schedule_id)
        except RecurringExpense.DoesNotExist as error:
            raise NotFound("Recurring expense not found.") from error
        serializer = RecurringExpenseInputSerializer(
            data=request.data,
            partial=True,
            context={"shop": shop},
        )
        serializer.is_valid(raise_exception=True)
        for field, value in serializer.validated_data.items():
            setattr(schedule, field, value)
        schedule.save()
        return Response(RecurringExpenseView._serialize(schedule))


class ExpenseNotificationView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"GET": SHOP_ROLES}

    def get(self, request):
        notifications = ExpenseNotification.objects.filter(
            shop=ExpenseView._shop(request),
            recipient=request.user,
        ).select_related("expense")[:100]
        return Response(
            {
                "notifications": ExpenseNotificationOutputSerializer(
                    notifications,
                    many=True,
                ).data
            }
        )


class ExpenseNotificationReadView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"POST": SHOP_ROLES}

    def post(self, request, notification_id):
        notification = ExpenseNotification.objects.filter(
            shop=ExpenseView._shop(request),
            recipient=request.user,
            pk=notification_id,
        ).first()
        if notification is None:
            raise NotFound("Expense notification not found.")
        if notification.read_at is None:
            notification.read_at = timezone.now()
            notification.save(update_fields=["read_at"])
        return Response({"read": True})


def _json_value(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _serialize_reversal_cash_movement(reversal):
    try:
        movement = reversal.cash_movement
    except AttributeError:
        return None
    return {
        "id": str(movement.client_id),
        "cash_session_id": str(movement.cash_session.client_id),
        "staff_id": str(movement.staff.client_id),
        "expense_payment_id": None,
        "expense_reversal_id": str(reversal.id),
        "movement_type": movement.movement_type,
        "amount_cents": movement.amount_cents,
        "note": movement.note,
        "created_at": movement.created_at.isoformat(),
    }
