from django.urls import path

from .views import (
    StaffPinResetRequestsView,
    StaffPinResetView,
    StaffPinView,
    StaffSyncView,
)

urlpatterns = [
    path("staff/sync/", StaffSyncView.as_view(), name="staff-sync"),
    path("staff/pin/", StaffPinView.as_view(), name="staff-pin"),
    path(
        "staff/pin-reset-requests/",
        StaffPinResetRequestsView.as_view(),
        name="staff-pin-reset-requests",
    ),
    path(
        "staff/accounts/<int:account_id>/pin/",
        StaffPinResetView.as_view(),
        name="staff-pin-reset",
    ),
]