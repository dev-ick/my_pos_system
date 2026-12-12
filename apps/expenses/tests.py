from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Sum
from django.test import override_settings
from django.utils import timezone as django_timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.cash_management.models import CashMovement, CashSession
from apps.shops.models import Shop
from apps.staff.models import StaffProfile

from .models import (
    Expense,
    ExpenseActivity,
    ExpenseAttachment,
    ExpenseCarryForward,
    ExpenseCategory,
    ExpenseNotification,
    ExpensePeriod,
    ExpensePayment,
    ExpensePaymentReversal,
    ExpensePaymentRequest,
    RecurringExpense,
)
from .services import generate_due_expenses

User = get_user_model()


class ExpenseApiTests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop A")
        self.other_shop = Shop.objects.create(name="Shop B")
        for name in ("Rent", "Utilities", "Other"):
            ExpenseCategory.objects.create(shop=self.shop, name=name)
        self.user = User.objects.create_user(
            username="owner@example.test",
            email="owner@example.test",
            password="A-Strong-Passphrase-8391",
            role=User.Role.OWNER,
            shop=self.shop,
        )
        self.client.force_authenticate(self.user)
        self.cashier = User.objects.create_user(
            username="cashier@example.test",
            email="cashier@example.test",
            password="Test-Password-8391",
            role=User.Role.CASHIER,
            shop=self.shop,
        )
        self.today = django_timezone.localdate()
        self.timestamp = datetime.combine(
            self.today,
            datetime.min.time(),
            tzinfo=timezone.utc,
        )
        self.cashier_staff = StaffProfile.objects.create(
            shop=self.shop,
            client_id=uuid.uuid4(),
            user=self.cashier,
            name="Cashier",
            role=StaffProfile.Role.CASHIER,
            created_at=self.timestamp,
            updated_at=self.timestamp,
        )
        self.cash_session = CashSession.objects.create(
            shop=self.shop,
            client_id=uuid.uuid4(),
            device_id=uuid.uuid4(),
            staff=self.cashier_staff,
            opening_float_cents=100000,
            status=CashSession.Status.OPEN,
            opened_at=self.timestamp,
            created_at=self.timestamp,
            updated_at=self.timestamp,
        )

    def create_expense(self, *, shop=None, **overrides):
        values = {
            "shop": shop or self.shop,
            "title": "Electricity tokens",
            "category": "Utilities",
            "amount_cents": 425000,
            "payment_method": Expense.PaymentMethod.CASH,
            "created_by": self.user,
            "created_at": self.timestamp,
            "updated_at": self.timestamp,
            "expense_date": self.timestamp.date(),
            "approval_status": Expense.ApprovalStatus.APPROVED,
        }
        values.update(overrides)
        if "expense_date" not in overrides:
            values["expense_date"] = values["created_at"].date()
        return Expense.objects.create(**values)

    def test_list_returns_shop_scoped_expense_totals_and_categories(self):
        self.create_expense()
        self.create_expense(
            title="Water bill",
            amount_cents=125000,
            payment_method=Expense.PaymentMethod.MPESA,
        )
        self.create_expense(shop=self.other_shop, amount_cents=900000)

        result = self.client.get(
            f"/api/expenses/?from={self.today.isoformat()}&to={self.today.isoformat()}"
        )

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["total_cents"], 550000)
        self.assertEqual(result.data["weekly_total_cents"], 550000)
        self.assertEqual(result.data["expense_count"], 2)
        self.assertEqual(
            result.data["categories"],
            [{"category": "Utilities", "amount_cents": 550000, "count": 2}],
        )
        self.assertEqual(len(result.data["expenses"]), 2)

    def test_list_returns_untruncated_daily_expense_totals(self):
        self.create_expense(amount_cents=100)
        self.create_expense(
            title="Previous day",
            amount_cents=250,
            created_at=self.timestamp - timedelta(days=1),
        )

        result = self.client.get(
            f"/api/expenses/?from={(self.today - timedelta(days=1)).isoformat()}"
            f"&to={self.today.isoformat()}"
        )

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(
            result.data["daily_totals"],
            [
                {
                    "date": (self.today - timedelta(days=1)).isoformat(),
                    "amount_cents": 250,
                },
                {"date": self.today.isoformat(), "amount_cents": 100},
            ],
        )

    def test_list_calculates_last_seven_days_within_selected_historical_range(self):
        report_end = self.today - timedelta(days=14)
        self.create_expense(
            amount_cents=100,
            created_at=datetime.combine(
                report_end - timedelta(days=3),
                datetime.min.time(),
                tzinfo=timezone.utc,
            ),
        )
        self.create_expense(
            amount_cents=250,
            created_at=datetime.combine(
                report_end - timedelta(days=8),
                datetime.min.time(),
                tzinfo=timezone.utc,
            ),
        )

        result = self.client.get(
            f"/api/expenses/?from={(report_end - timedelta(days=30)).isoformat()}"
            f"&to={report_end.isoformat()}"
        )

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["weekly_total_cents"], 100)

    def test_create_saves_expense_for_authenticated_shop_and_actor(self):
        result = self.client.post(
            "/api/expenses/",
            {
                "title": "Monthly rent",
                "category": "Rent",
                "amount_cents": 2400000,
                "payment_method": Expense.PaymentMethod.MPESA,
                "self_authorized": True,
            },
            format="json",
        )

        self.assertEqual(result.status_code, status.HTTP_201_CREATED)
        expense = Expense.objects.get(id=result.data["id"])
        self.assertEqual(expense.shop, self.shop)
        self.assertEqual(expense.created_by, self.user)
        self.assertEqual(expense.amount_cents, 2400000)
        self.assertEqual(expense.approval_status, Expense.ApprovalStatus.APPROVED)
        self.assertEqual(
            ExpenseActivity.objects.filter(
                expense=expense,
                event_type=ExpenseActivity.EventType.SELF_AUTHORIZED,
            ).count(),
            1,
        )

    def test_create_rejects_invalid_amount(self):
        result = self.client.post(
            "/api/expenses/",
            {
                "title": "Monthly rent",
                "category": "Rent",
                "amount_cents": 0,
                "payment_method": Expense.PaymentMethod.CASH,
            },
            format="json",
        )

        self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Expense.objects.count(), 0)

    def test_create_rejects_expenses_for_a_closed_month(self):
        previous_month_end = self.today.replace(day=1) - timedelta(days=1)
        result = self.client.post(
            "/api/expenses/",
            {
                "title": "Prior month rent",
                "category": "Rent",
                "amount_cents": 1000,
                "expense_date": previous_month_end.isoformat(),
                "self_authorized": True,
            },
            format="json",
        )

        self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(Expense.objects.exists())

    def test_carry_forward_payment_does_not_change_closed_month_snapshot(self):
        previous_month_end = self.today.replace(day=1) - timedelta(days=1)
        old_expense = self.create_expense(
            title="Prior month electricity",
            amount_cents=1000,
            expense_date=previous_month_end,
            created_at=datetime.combine(
                previous_month_end,
                datetime.min.time(),
                tzinfo=timezone.utc,
            ),
        )
        second_expense_date = previous_month_end - timedelta(days=1)
        second_old_expense = self.create_expense(
            title="Prior month rent",
            category="Rent",
            amount_cents=500,
            expense_date=second_expense_date,
            created_at=datetime.combine(
                second_expense_date,
                datetime.min.time(),
                tzinfo=timezone.utc,
            ),
        )
        month_start = previous_month_end.replace(day=1)
        historical_path = (
            f"/api/expenses/?from={month_start.isoformat()}"
            f"&to={previous_month_end.isoformat()}"
        )
        historical_before = self.client.get(historical_path)
        self.assertEqual(historical_before.status_code, status.HTTP_200_OK)
        self.assertEqual(
            historical_before.data["expenses"][0]["outstanding_cents"],
            1000,
        )

        carry_forward = ExpenseCarryForward.objects.get(
            period__shop=self.shop,
            period__year=self.today.year,
            period__month=self.today.month,
            expense=old_expense,
        )
        second_carry_forward = ExpenseCarryForward.objects.get(
            period__shop=self.shop,
            period__year=self.today.year,
            period__month=self.today.month,
            expense=second_old_expense,
        )
        direct_payment = self.client.post(
            f"/api/expenses/{old_expense.pk}/payments/",
            {
                "amount_cents": 400,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(
            direct_payment.status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        payment = self.client.post(
            f"/api/expenses/carry-forwards/{carry_forward.pk}/payments/",
            {
                "id": str(uuid.uuid4()),
                "amount_cents": 400,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(payment.status_code, status.HTTP_201_CREATED)
        self.assertEqual(payment.data["carry_forward_id"], str(carry_forward.pk))
        self.assertEqual(
            payment.data["cash_movement"]["movement_type"],
            "EXPENSE_PAYMENT",
        )
        self.assertEqual(
            payment.data["cash_movement"]["note"],
            "Carry-forward payment: Prior month electricity",
        )
        second_payment = self.client.post(
            f"/api/expenses/carry-forwards/{second_carry_forward.pk}/payments/",
            {
                "id": str(uuid.uuid4()),
                "amount_cents": 200,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(
            second_payment.status_code,
            status.HTTP_201_CREATED,
        )

        historical_after = self.client.get(historical_path)
        self.assertEqual(historical_after.status_code, status.HTTP_200_OK)
        self.assertEqual(
            historical_after.data["expenses"][0]["outstanding_cents"],
            1000,
        )
        current = self.client.get(
            f"/api/expenses/?from={self.today.replace(day=1).isoformat()}"
            f"&to={self.today.isoformat()}"
        )
        debt = next(
            row
            for row in current.data["carry_forward_debts"]
            if row["expense_id"] == str(old_expense.pk)
        )
        self.assertEqual(debt["paid_cents"], 400)
        self.assertEqual(debt["outstanding_cents"], 600)
        self.assertEqual(current.data["total_cents"], 600)
        self.assertEqual(current.data["summary"]["carry_forward_paid_cents"], 600)
        self.assertEqual(
            current.data["categories"],
            [{"category": "Carried forward", "amount_cents": 600, "count": 2}],
        )
        paid_expenses = [
            row
            for row in current.data["expenses"]
            if row.get("is_carry_forward_payment")
        ]
        self.assertCountEqual(
            [row["amount_cents"] for row in paid_expenses],
            [400, 200],
        )
        self.assertEqual(
            current.data["debt_summary"]["new_expenses_cents"],
            0,
        )
        self.assertEqual(
            current.data["debt_summary"]["ending_total_debt_cents"],
            900,
        )
        self.client.force_authenticate(self.cashier)
        cashier_report = self.client.get(
            f"/api/expenses/?from={self.today.replace(day=1).isoformat()}"
            f"&to={self.today.isoformat()}"
        )
        self.assertEqual(cashier_report.data["total_cents"], 600)
        self.assertNotIn("carry_forward_debts", cashier_report.data)
        self.assertFalse(
            any(
                row.get("is_carry_forward_payment")
                for row in cashier_report.data["expenses"]
            )
        )
        denied_payment = self.client.post(
            f"/api/expenses/carry-forwards/{carry_forward.pk}/payments/",
            {},
            format="json",
        )
        self.assertEqual(denied_payment.status_code, status.HTTP_403_FORBIDDEN)

    def test_late_approval_becomes_current_adjustment_without_rewriting_snapshot(self):
        previous_month_end = self.today.replace(day=1) - timedelta(days=1)
        pending = self.create_expense(
            title="Prior month pending bill",
            amount_cents=2000,
            expense_date=previous_month_end,
            approval_status=Expense.ApprovalStatus.PENDING_APPROVAL,
            created_at=datetime.combine(
                previous_month_end,
                datetime.min.time(),
                tzinfo=timezone.utc,
            ),
        )
        month_start = previous_month_end.replace(day=1)
        historical_path = (
            f"/api/expenses/?from={month_start.isoformat()}"
            f"&to={previous_month_end.isoformat()}"
        )
        historical_before = self.client.get(historical_path)
        self.assertEqual(historical_before.status_code, status.HTTP_200_OK)
        self.assertEqual(
            historical_before.data["expenses"][0]["approval_status"],
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )

        rejected = self.client.post(
            f"/api/expenses/{pending.pk}/review/reject/",
            {"reason": "The closed period is immutable."},
            format="json",
        )
        self.assertEqual(rejected.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            Expense.objects.get(pk=pending.pk).approval_status,
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )

        approved = self.client.post(
            f"/api/expenses/{pending.pk}/review/approve/",
            {},
            format="json",
        )
        self.assertEqual(approved.status_code, status.HTTP_200_OK)
        adjustment = Expense.objects.get(pk=approved.data["id"])
        self.assertEqual(adjustment.expense_date, self.today)
        self.assertEqual(adjustment.source_expense, pending)
        self.assertEqual(
            pending.__class__.objects.get(pk=pending.pk).approval_status,
            Expense.ApprovalStatus.CANCELLED,
        )

        historical_after = self.client.get(historical_path)
        self.assertEqual(historical_after.status_code, status.HTTP_200_OK)
        self.assertEqual(
            historical_after.data["expenses"][0]["approval_status"],
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )
        period = ExpensePeriod.objects.get(
            shop=self.shop,
            year=previous_month_end.year,
            month=previous_month_end.month,
        )
        self.assertIsNotNone(period.report_snapshot)

    def test_list_rejects_invalid_date_range_and_requires_authentication(self):
        result = self.client.get(
            f"/api/expenses/?from={(self.today + timedelta(days=1)).isoformat()}"
            f"&to={self.today.isoformat()}"
        )
        self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)

        self.client.force_authenticate(user=None)
        result = self.client.get("/api/expenses/")
        self.assertEqual(result.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_manager_creation_requires_explicit_self_authorization(self):
        payload = {
            "title": "Rent",
            "category": "Rent",
            "amount_cents": 1000,
        }
        rejected = self.client.post("/api/expenses/", payload, format="json")
        self.assertEqual(rejected.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(Expense.objects.count(), 0)

        payload["self_authorized"] = True
        created = self.client.post("/api/expenses/", payload, format="json")
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            created.data["approval_status"],
            Expense.ApprovalStatus.APPROVED,
        )

    def test_cashier_expense_waits_for_manager_approval_and_rejection_history_survives(self):
        self.client.force_authenticate(self.cashier)
        created = self.client.post(
            "/api/expenses/",
            {
                "title": "Power",
                "category": "Utilities",
                "amount_cents": 1000,
            },
            format="json",
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            created.data["approval_status"],
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )
        expense_id = created.data["id"]
        self.assertTrue(
            ExpenseNotification.objects.filter(
                recipient=self.user,
                expense_id=expense_id,
            ).exists()
        )

        forbidden = self.client.post(
            f"/api/expenses/{expense_id}/review/approve/",
            {},
            format="json",
        )
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)
        self.client.force_authenticate(self.user)
        rejected = self.client.post(
            f"/api/expenses/{expense_id}/review/reject/",
            {"reason": "Add the utility receipt reference."},
            format="json",
        )
        self.assertEqual(rejected.status_code, status.HTTP_200_OK)
        self.assertEqual(
            rejected.data["approval_status"],
            Expense.ApprovalStatus.REJECTED,
        )
        self.client.force_authenticate(self.cashier)
        resubmitted = self.client.post(
            f"/api/expenses/{expense_id}/resubmit/",
            {"description": "Receipt reference added"},
            format="json",
        )
        self.assertEqual(resubmitted.status_code, status.HTTP_200_OK)
        self.assertEqual(
            resubmitted.data["approval_status"],
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )
        activity = ExpenseActivity.objects.filter(expense_id=expense_id)
        self.assertTrue(
            activity.filter(
                event_type=ExpenseActivity.EventType.REJECTED,
                reason="Add the utility receipt reference.",
            ).exists()
        )
        self.assertTrue(
            activity.filter(
                event_type=ExpenseActivity.EventType.RESUBMITTED,
            ).exists()
        )

    def test_partial_cash_payments_update_expense_and_cash_session_ledger(self):
        expense = self.create_expense(amount_cents=1000)
        first = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "id": str(uuid.uuid4()),
                "amount_cents": 400,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data["cash_movement"]["movement_type"], "EXPENSE_PAYMENT")
        partial = self.client.get(f"/api/expenses/{expense.pk}/")
        self.assertEqual(partial.data["payment_status"], "PARTIALLY_PAID")

        second = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "id": str(uuid.uuid4()),
                "amount_cents": 600,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        updated = self.client.get(f"/api/expenses/{expense.pk}/")
        self.assertEqual(updated.data["payment_status"], "PAID")
        self.assertEqual(updated.data["outstanding_cents"], 0)
        self.assertEqual(updated.data["total_paid_cents"], 1000)
        self.assertEqual(
            CashMovement.objects.filter(
                cash_session=self.cash_session,
                movement_type=CashMovement.MovementType.EXPENSE_PAYMENT,
            ).aggregate(total=Sum("amount_cents"))["total"],
            1000,
        )

    def test_payment_cannot_exceed_outstanding_or_be_posted_by_cashier(self):
        expense = self.create_expense(amount_cents=500)
        previous_month_end = self.today.replace(day=1) - timedelta(days=1)
        backdated = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "amount_cents": 100,
                "method": "CASH",
                "payment_date": previous_month_end.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(backdated.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ExpensePayment.objects.filter(expense=expense).exists())

        self.client.force_authenticate(self.cashier)
        denied = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "amount_cents": 100,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
            },
            format="json",
        )
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(self.user)
        too_much = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "amount_cents": 501,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(too_much.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ExpensePayment.objects.filter(expense=expense).exists())

    def test_mpesa_payment_requires_reference_and_does_not_change_cash(self):
        expense = self.create_expense(amount_cents=1000)
        invalid = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "amount_cents": 500,
                "method": "MPESA",
                "payment_date": self.today.isoformat(),
            },
            format="json",
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)

        result = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "amount_cents": 500,
                "method": "MPESA",
                "payment_date": self.today.isoformat(),
                "reference": "QAB1234567",
            },
            format="json",
        )
        self.assertEqual(result.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(result.data["cash_movement"])
        self.assertEqual(CashMovement.objects.count(), 0)

    def test_cashier_request_does_not_post_until_manager_confirms(self):
        expense = self.create_expense(amount_cents=1000)
        self.client.force_authenticate(self.cashier)
        request = self.client.post(
            f"/api/expenses/{expense.pk}/payment-requests/",
            {
                "id": str(uuid.uuid4()),
                "amount_cents": 400,
                "payment_date": self.today.isoformat(),
                "reference": "Till payout",
            },
            format="json",
        )
        self.assertEqual(request.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ExpensePayment.objects.count(), 0)
        self.assertEqual(CashMovement.objects.count(), 0)
        self.assertEqual(
            ExpensePaymentRequest.objects.get(pk=request.data["id"]).status,
            ExpensePaymentRequest.Status.PENDING,
        )

        self.client.force_authenticate(self.user)
        confirmed = self.client.post(
            f"/api/expenses/payment-requests/{request.data['id']}/confirm/",
            {"cash_session_id": str(self.cash_session.client_id)},
            format="json",
        )
        self.assertEqual(confirmed.status_code, status.HTTP_200_OK)
        self.assertEqual(ExpensePayment.objects.filter(expense=expense).count(), 1)
        self.assertEqual(CashMovement.objects.count(), 1)
        self.assertEqual(
            ExpensePaymentRequest.objects.get(pk=request.data["id"]).status,
            ExpensePaymentRequest.Status.CONFIRMED,
        )

        duplicate = self.client.post(
            f"/api/expenses/payment-requests/{request.data['id']}/confirm/",
            {"cash_session_id": str(self.cash_session.client_id)},
            format="json",
        )
        self.assertEqual(duplicate.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(ExpensePayment.objects.count(), 1)

    def test_cash_payment_reversal_restores_ledger_and_is_idempotent(self):
        expense = self.create_expense(amount_cents=1000)
        payment = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "id": str(uuid.uuid4()),
                "amount_cents": 800,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        payment_id = payment.data["id"]
        reversal_id = str(uuid.uuid4())
        payload = {
            "id": reversal_id,
            "amount_cents": 300,
            "reason": "Duplicate cash payment entry",
            "cash_session_id": str(self.cash_session.client_id),
        }
        first = self.client.post(
            f"/api/expenses/payments/{payment_id}/reverse/",
            payload,
            format="json",
        )
        second = self.client.post(
            f"/api/expenses/payments/{payment_id}/reverse/",
            payload,
            format="json",
        )
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ExpensePaymentReversal.objects.count(), 1)
        self.assertEqual(
            CashMovement.objects.filter(
                movement_type=CashMovement.MovementType.EXPENSE_REVERSAL,
            ).count(),
            1,
        )
        refreshed = self.client.get(f"/api/expenses/{expense.pk}/")
        self.assertEqual(refreshed.data["total_paid_cents"], 500)
        self.assertEqual(refreshed.data["outstanding_cents"], 500)

    def test_material_approved_expense_edit_requires_reapproval(self):
        expense = self.create_expense(amount_cents=1000)
        result = self.client.patch(
            f"/api/expenses/{expense.pk}/",
            {"amount_cents": 1200},
            format="json",
        )
        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(
            result.data["approval_status"],
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )
        self.assertTrue(
            ExpenseActivity.objects.filter(
                expense=expense,
                event_type=ExpenseActivity.EventType.MATERIAL_EDIT,
            ).exists()
        )
        blocked = self.client.post(
            f"/api/expenses/{expense.pk}/payments/",
            {
                "amount_cents": 100,
                "method": "CASH",
                "payment_date": self.today.isoformat(),
                "cash_session_id": str(self.cash_session.client_id),
            },
            format="json",
        )
        self.assertEqual(blocked.status_code, status.HTTP_400_BAD_REQUEST)

    def test_cashier_can_save_edit_submit_and_cancel_draft(self):
        self.client.force_authenticate(self.cashier)
        created = self.client.post(
            "/api/expenses/",
            {
                "title": "Taxi fare",
                "category": "Utilities",
                "amount_cents": 1200,
                "save_as_draft": True,
            },
            format="json",
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        expense_id = created.data["id"]
        self.assertEqual(
            created.data["approval_status"],
            Expense.ApprovalStatus.DRAFT,
        )

        updated = self.client.patch(
            f"/api/expenses/{expense_id}/",
            {"title": "Updated taxi fare"},
            format="json",
        )
        self.assertEqual(updated.status_code, status.HTTP_200_OK)
        self.assertEqual(updated.data["title"], "Updated taxi fare")

        submitted = self.client.post(
            f"/api/expenses/{expense_id}/submit/",
            {},
            format="json",
        )
        self.assertEqual(submitted.status_code, status.HTTP_200_OK)
        self.assertEqual(
            submitted.data["approval_status"],
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )

        cancelled = self.client.post(
            f"/api/expenses/{expense_id}/cancel/",
            {"reason": "Entered in error"},
            format="json",
        )
        self.assertEqual(cancelled.status_code, status.HTTP_200_OK)
        self.assertEqual(
            cancelled.data["approval_status"],
            Expense.ApprovalStatus.CANCELLED,
        )
        self.assertTrue(
            ExpenseActivity.objects.filter(
                expense_id=expense_id,
                event_type=ExpenseActivity.EventType.CANCELLED,
                reason="Entered in error",
            ).exists()
        )

    def test_manager_draft_requires_authorization_before_submission(self):
        created = self.client.post(
            "/api/expenses/",
            {
                "title": "Office rent",
                "category": "Rent",
                "amount_cents": 1500,
                "save_as_draft": True,
            },
            format="json",
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        expense_id = created.data["id"]

        unauthorized = self.client.post(
            f"/api/expenses/{expense_id}/submit/",
            {"self_authorized": False},
            format="json",
        )
        self.assertEqual(unauthorized.status_code, status.HTTP_400_BAD_REQUEST)

        authorized = self.client.post(
            f"/api/expenses/{expense_id}/submit/",
            {"self_authorized": True},
            format="json",
        )
        self.assertEqual(authorized.status_code, status.HTTP_200_OK)
        self.assertEqual(
            authorized.data["approval_status"],
            Expense.ApprovalStatus.APPROVED,
        )

    def test_expense_history_search_and_pagination_preserve_report_totals(self):
        self.create_expense(title="Water bill", amount_cents=1000)
        self.create_expense(title="Water delivery", amount_cents=2000)
        self.create_expense(title="Office rent", amount_cents=3000)

        first_page = self.client.get(
            f"/api/expenses/?from={self.today.isoformat()}&to={self.today.isoformat()}"
            "&history=true&page=1&page_size=1&search=water"
        )
        self.assertEqual(first_page.status_code, status.HTTP_200_OK)
        self.assertEqual(first_page.data["pagination"]["count"], 2)
        self.assertEqual(first_page.data["pagination"]["page"], 1)
        self.assertTrue(first_page.data["pagination"]["has_next"])
        self.assertEqual(first_page.data["total_cents"], 6000)
        self.assertEqual(len(first_page.data["expenses"]), 1)

        second_page = self.client.get(
            f"/api/expenses/?from={self.today.isoformat()}&to={self.today.isoformat()}"
            "&history=true&page=2&page_size=1&search=water"
        )
        self.assertEqual(second_page.status_code, status.HTTP_200_OK)
        self.assertEqual(second_page.data["pagination"]["page"], 2)
        self.assertFalse(second_page.data["pagination"]["has_next"])
        self.assertEqual(len(second_page.data["expenses"]), 1)

    def test_expense_receipt_upload_and_download_are_shop_scoped(self):
        expense = self.create_expense()
        image_bytes = b"\xff\xd8\xff" + b"expense-receipt"
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                uploaded = self.client.post(
                    f"/api/expenses/{expense.pk}/attachments/",
                    {
                        "file": SimpleUploadedFile(
                            "receipt.jpg",
                            image_bytes,
                            content_type="image/jpeg",
                        )
                    },
                    format="multipart",
                )
                self.assertEqual(uploaded.status_code, status.HTTP_201_CREATED)
                self.assertEqual(uploaded.data["content_type"], "image/jpeg")
                self.assertEqual(uploaded.data["file_size"], len(image_bytes))

                download = self.client.get(
                    f"/api/expenses/{expense.pk}/attachments/"
                    f"{uploaded.data['id']}/"
                )
                self.assertEqual(download.status_code, status.HTTP_200_OK)
                self.assertEqual(b"".join(download.streaming_content), image_bytes)

                invalid = self.client.post(
                    f"/api/expenses/{expense.pk}/attachments/",
                    {
                        "file": SimpleUploadedFile(
                            "not-an-image.jpg",
                            b"not an image",
                            content_type="image/jpeg",
                        )
                    },
                    format="multipart",
                )
                self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)

                other_shop_expense = self.create_expense(shop=self.other_shop)
                forbidden = self.client.get(
                    f"/api/expenses/{other_shop_expense.pk}/attachments/"
                    f"{uploaded.data['id']}/"
                )
                self.assertEqual(forbidden.status_code, status.HTTP_404_NOT_FOUND)

    def test_receipt_delete_keeps_file_if_audit_recording_fails(self):
        expense = self.create_expense()
        image_bytes = b"\xff\xd8\xff" + b"expense-receipt"
        with tempfile.TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                uploaded = self.client.post(
                    f"/api/expenses/{expense.pk}/attachments/",
                    {
                        "file": SimpleUploadedFile(
                            "receipt.jpg",
                            image_bytes,
                            content_type="image/jpeg",
                        )
                    },
                    format="multipart",
                )
                attachment = ExpenseAttachment.objects.get(pk=uploaded.data["id"])
                file_path = Path(attachment.file.path)

                with patch(
                    "apps.expenses.views.record_activity",
                    side_effect=RuntimeError("Audit storage unavailable."),
                ):
                    with self.assertRaises(RuntimeError):
                        self.client.delete(
                            f"/api/expenses/{expense.pk}/attachments/"
                            f"{attachment.pk}/"
                        )

                self.assertTrue(
                    ExpenseAttachment.objects.filter(pk=attachment.pk).exists()
                )
                self.assertTrue(file_path.exists())

                with self.captureOnCommitCallbacks(execute=True):
                    deleted = self.client.delete(
                        f"/api/expenses/{expense.pk}/attachments/"
                        f"{attachment.pk}/"
                    )

                self.assertEqual(deleted.status_code, status.HTTP_204_NO_CONTENT)
                self.assertFalse(ExpenseAttachment.objects.filter(pk=attachment.pk).exists())
                self.assertFalse(file_path.exists())

    def test_recurring_generation_is_approval_gated_and_idempotent(self):
        schedule = RecurringExpense.objects.create(
            shop=self.shop,
            title="Monthly rent",
            category="Rent",
            amount_cents=10000,
            frequency=RecurringExpense.Frequency.MONTHLY,
            start_date=self.today,
            next_generation_date=self.today,
            end_date=self.today,
            created_by=self.user,
        )
        self.assertEqual(generate_due_expenses(shop=self.shop, on_date=self.today), 1)
        self.assertEqual(generate_due_expenses(shop=self.shop, on_date=self.today), 0)
        generated = Expense.objects.get(recurring_expense=schedule)
        self.assertEqual(generated.amount_cents, schedule.amount_cents)
        self.assertEqual(
            generated.approval_status,
            Expense.ApprovalStatus.PENDING_APPROVAL,
        )
        self.assertTrue(
            ExpenseNotification.objects.filter(
                expense=generated,
                event_type="RECURRING_EXPENSE",
            ).exists()
        )
