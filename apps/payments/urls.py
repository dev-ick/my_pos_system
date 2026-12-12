from django.urls import path

from .views import (
    C2BConfirmationView,
    C2BReceiptVerificationView,
    C2BUrlRegistrationView,
    C2BValidationView,
    PaymentSyncView,
    StkCallbackView,
    StkPushView,
)

urlpatterns = [
    path("payments/sync/", PaymentSyncView.as_view(), name="payment-sync"),
    path("payments/stk/", StkPushView.as_view(), name="stk-push"),
    path("payments/c2b/register/", C2BUrlRegistrationView.as_view(), name="c2b-register"),
    path("payments/c2b/verify/", C2BReceiptVerificationView.as_view(), name="c2b-verify"),
    path("payments/callbacks/stk/", StkCallbackView.as_view(), name="stk-callback"),
    path("payments/callbacks/c2b/validation/", C2BValidationView.as_view(), name="c2b-validation"),
    path("payments/callbacks/c2b/confirmation/", C2BConfirmationView.as_view(), name="c2b-confirmation"),
]