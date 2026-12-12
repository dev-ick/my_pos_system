from rest_framework import response, status
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from apps.accounts.permissions import SHOP_ROLES, ShopRolePermission
from apps.audit.services import record_event

from .models import CashMovement, CashSession
from .serializers import (
    CashMovementOutputSerializer,
    CashSessionOutputSerializer,
    CashSyncSerializer,
)


class CashSyncView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {"GET": SHOP_ROLES, "POST": SHOP_ROLES}

    def get(self, request):
        shop = self._shop(request)
        return response.Response(self._snapshot(shop))

    def post(self, request):
        shop = self._shop(request)
        serializer = CashSyncSerializer(data=request.data, context={"shop": shop})
        serializer.is_valid(raise_exception=True)
        synced = serializer.save()
        record_event(
            shop=shop,
            actor=request.user,
            event_type="cash.synced",
            entity_type="cash_sessions",
            metadata=synced,
        )
        return response.Response(
            {"synced": synced, **self._snapshot(shop)},
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _shop(request):
        shop = request.user.shop
        if shop is None or not shop.is_active:
            raise NotFound("No active shop is attached to this account.")
        return shop

    @staticmethod
    def _snapshot(shop):
        return {
            "sessions": CashSessionOutputSerializer(
                CashSession.objects.filter(shop=shop).select_related(
                    "staff",
                    "closed_by",
                ),
                many=True,
            ).data,
            "movements": CashMovementOutputSerializer(
                CashMovement.objects.filter(shop=shop).select_related(
                    "cash_session",
                    "staff",
                    "payment",
                    "sales_return",
                    "expense_payment",
                    "expense_reversal",
                    "recorded_by",
                ),
                many=True,
            ).data,
        }
