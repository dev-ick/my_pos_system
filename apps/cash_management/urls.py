from django.urls import path

from .views import CashSyncView

urlpatterns = [
    path("cash/sync/", CashSyncView.as_view(), name="cash-sync"),
]
