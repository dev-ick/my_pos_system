from rest_framework import permissions, response, status
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.accounts.permissions import (
    OWNER_MANAGER_ROLES,
    SHOP_ROLES,
    ShopRolePermission,
)

from .models import Purchase, PurchaseItem, Supplier
from .serializers import (
    PurchaseItemOutputSerializer,
    PurchaseOutputSerializer,
    PurchaseSyncSerializer,
    SupplierOutputSerializer,
)


class PurchaseSyncView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {
        "GET": SHOP_ROLES,
        "POST": OWNER_MANAGER_ROLES,
    }

    def get(self, request):
        shop = self._shop(request)
        return response.Response(self._snapshot(shop))

    def post(self, request):
        shop = self._shop(request)
        serializer = PurchaseSyncSerializer(data=request.data, context={"shop": shop})
        serializer.is_valid(raise_exception=True)
        counts = serializer.save()
        record_event(
            shop=shop,
            actor=request.user,
            event_type="purchases.synced",
            entity_type="purchases",
            metadata=counts,
        )
        return response.Response(
            {"synced": counts, **self._snapshot(shop)},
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
            "suppliers": SupplierOutputSerializer(
                Supplier.objects.filter(shop=shop), many=True
            ).data,
            "purchases": PurchaseOutputSerializer(
                Purchase.objects.filter(shop=shop).select_related("supplier", "staff"),
                many=True,
            ).data,
            "items": PurchaseItemOutputSerializer(
                PurchaseItem.objects.filter(shop=shop).select_related(
                    "purchase",
                    "product_variant",
                ),
                many=True,
            ).data,
        }