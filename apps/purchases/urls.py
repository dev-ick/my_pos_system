from django.urls import path

from .views import PurchaseSyncView

urlpatterns = [
    path("purchases/sync/", PurchaseSyncView.as_view(), name="purchase-sync"),
]