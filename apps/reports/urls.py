from django.urls import path

from .views import ShopSummaryReportView

urlpatterns = [
    path("", ShopSummaryReportView.as_view(), name="shop-summary-report"),
]