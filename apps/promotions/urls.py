from django.urls import path

from .views import PromotionSyncView

urlpatterns = [
    path("promotions/sync/", PromotionSyncView.as_view(), name="promotion-sync"),
]