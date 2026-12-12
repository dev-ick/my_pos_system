from django.urls import path

from .views import (
    InventorySyncView,
    RestockRequestApprovalView,
    RestockRequestView,
)

urlpatterns = [
    path(
        "inventory/restock-requests/approve/",
        RestockRequestApprovalView.as_view(),
        name="inventory-restock-requests-approve",
    ),
    path(
        "inventory/restock-requests/",
        RestockRequestView.as_view(),
        name="inventory-restock-requests",
    ),
    path(
        "inventory/restock-requests/<int:request_id>/",
        RestockRequestView.as_view(),
        name="inventory-restock-request-review",
    ),
    path("inventory/sync/", InventorySyncView.as_view(), name="inventory-sync"),
]