from rest_framework import permissions, response, status
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.accounts.permissions import (
	OWNER_MANAGER_ROLES,
	SHOP_ROLES,
	ShopRolePermission,
)

from .models import Promotion, PromotionVariant
from .serializers import (
    PromotionOutputSerializer,
    PromotionSyncSerializer,
    PromotionVariantOutputSerializer,
)


class PromotionSyncView(APIView):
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
        serializer = PromotionSyncSerializer(
            data=request.data,
            context={"shop": shop},
        )
        serializer.is_valid(raise_exception=True)
        counts = serializer.save()
        record_event(
            shop=shop,
            actor=request.user,
            event_type="promotions.synced",
            entity_type="promotions",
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
            "promotions": PromotionOutputSerializer(
                Promotion.objects.filter(shop=shop), many=True
            ).data,
            "variants": PromotionVariantOutputSerializer(
                PromotionVariant.objects.filter(shop=shop).select_related(
                    "promotion",
                    "product_variant",
                ),
                many=True,
            ).data,
        }