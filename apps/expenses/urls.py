from django.urls import path

from .views import (
    ExpenseAttachmentCollectionView,
    ExpenseAttachmentDetailView,
    ExpenseCategoryDetailView,
    ExpenseCategoryView,
    ExpenseCancelView,
    ExpenseCarryForwardPaymentView,
    ExpenseDraftSubmitView,
    ExpenseDetailView,
    ExpenseNotificationReadView,
    ExpenseNotificationView,
    ExpensePaymentRequestReviewView,
    ExpensePaymentRequestView,
    ExpensePaymentReversalView,
    ExpensePaymentView,
    ExpenseResubmitView,
    ExpenseReviewView,
    ExpenseView,
    RecurringExpenseDetailView,
    RecurringExpenseView,
)

urlpatterns = [
    path("", ExpenseView.as_view(), name="expenses"),
    path("categories/", ExpenseCategoryView.as_view(), name="expense-categories"),
    path(
        "categories/<int:category_id>/",
        ExpenseCategoryDetailView.as_view(),
        name="expense-category-detail",
    ),
    path(
        "<uuid:expense_id>/cancel/",
        ExpenseCancelView.as_view(),
        name="expense-cancel",
    ),
    path(
        "<uuid:expense_id>/submit/",
        ExpenseDraftSubmitView.as_view(),
        name="expense-draft-submit",
    ),
    path(
        "<uuid:expense_id>/attachments/",
        ExpenseAttachmentCollectionView.as_view(),
        name="expense-attachments",
    ),
    path(
        "<uuid:expense_id>/attachments/<uuid:attachment_id>/",
        ExpenseAttachmentDetailView.as_view(),
        name="expense-attachment-detail",
    ),
    path("recurring/", RecurringExpenseView.as_view(), name="recurring-expenses"),
    path(
        "recurring/<int:schedule_id>/",
        RecurringExpenseDetailView.as_view(),
        name="recurring-expense-detail",
    ),
    path("notifications/", ExpenseNotificationView.as_view(), name="expense-notifications"),
    path(
        "notifications/<int:notification_id>/read/",
        ExpenseNotificationReadView.as_view(),
        name="expense-notification-read",
    ),
    path("<uuid:expense_id>/", ExpenseDetailView.as_view(), name="expense-detail"),
    path(
        "<uuid:expense_id>/review/<str:action>/",
        ExpenseReviewView.as_view(),
        name="expense-review",
    ),
    path(
        "<uuid:expense_id>/resubmit/",
        ExpenseResubmitView.as_view(),
        name="expense-resubmit",
    ),
    path(
        "<uuid:expense_id>/payments/",
        ExpensePaymentView.as_view(),
        name="expense-payments",
    ),
    path(
        "carry-forwards/<uuid:carry_forward_id>/payments/",
        ExpenseCarryForwardPaymentView.as_view(),
        name="expense-carry-forward-payments",
    ),
    path(
        "<uuid:expense_id>/payment-requests/",
        ExpensePaymentRequestView.as_view(),
        name="expense-payment-requests",
    ),
    path(
        "payment-requests/<uuid:request_id>/<str:action>/",
        ExpensePaymentRequestReviewView.as_view(),
        name="expense-payment-request-review",
    ),
    path(
        "payments/<uuid:payment_id>/reverse/",
        ExpensePaymentReversalView.as_view(),
        name="expense-payment-reversal",
    ),
]
