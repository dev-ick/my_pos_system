from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView

from .tokens import ActiveShopTokenRefreshSerializer
from .views import (
    CurrentAccountView,
    EmailLoginView,
    RegisterOwnerView,
    ShopAccountDetailView,
    ShopAccountsView,
)


class ActiveShopTokenRefreshView(TokenRefreshView):
    serializer_class = ActiveShopTokenRefreshSerializer


urlpatterns = [
    path("auth/register/", RegisterOwnerView.as_view(), name="account-register"),
    path("auth/login/", EmailLoginView.as_view(), name="account-login"),
    path(
        "auth/refresh/",
        ActiveShopTokenRefreshView.as_view(),
        name="token-refresh",
    ),
    path("auth/me/", CurrentAccountView.as_view(), name="current-account"),
    path("auth/accounts/", ShopAccountsView.as_view(), name="shop-accounts"),
    path(
        "auth/accounts/<int:account_id>/",
        ShopAccountDetailView.as_view(),
        name="shop-account-detail",
    ),
]