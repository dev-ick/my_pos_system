from django.urls import path

from .views import SalesReturnSyncView, SalesSyncView

urlpatterns = [
    path("sales/sync/", SalesSyncView.as_view(), name="sales-sync"),
    path("sales/returns/sync/", SalesReturnSyncView.as_view(), name="sales-return-sync"),
]