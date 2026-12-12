from django.urls import path

from .views import CurrentShopView

urlpatterns = [
    path("shops/me/", CurrentShopView.as_view(), name="current-shop"),
]