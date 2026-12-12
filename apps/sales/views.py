from rest_framework import permissions, response, status
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.accounts.permissions import (
	OWNER_MANAGER_ROLES,
	SHOP_ROLES,
	ShopRolePermission,
)

from .models import Sale, SaleItem, SalesReturn, SalesReturnItem
from .serializers import (
	SaleItemOutputSerializer,
	SaleOutputSerializer,
	SalesReturnInputSerializer,
	SalesReturnItemInputSerializer,
	SalesReturnItemOutputSerializer,
	SalesReturnOutputSerializer,
	SalesReturnSyncSerializer,
	SalesSyncSerializer,
)


class SalesSyncView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"GET": SHOP_ROLES, "POST": SHOP_ROLES}

	def get(self, request):
		shop = self._shop(request)
		return response.Response(self._snapshot(shop))

	def post(self, request):
		shop = self._shop(request)
		serializer = SalesSyncSerializer(data=request.data, context={"shop": shop})
		serializer.is_valid(raise_exception=True)
		synced = serializer.save()
		record_event(
			shop=shop,
			actor=request.user,
			event_type="sales.synced",
			entity_type="sales",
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
			"sales": SaleOutputSerializer(
				Sale.objects.filter(shop=shop).select_related("staff"),
				many=True,
			).data,
			"items": SaleItemOutputSerializer(
				SaleItem.objects.filter(shop=shop).select_related(
					"sale",
					"product_variant",
				),
				many=True,
			).data,
		}


class SalesReturnSyncView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {
		"GET": SHOP_ROLES,
		"POST": SHOP_ROLES,
	}

	def get(self, request):
		shop = SalesSyncView._shop(request)
		return response.Response(self._snapshot(shop))

	def post(self, request):
		shop = SalesSyncView._shop(request)
		serializer = SalesReturnSyncSerializer(
			data=request.data,
			context={"shop": shop, "request": request},
		)
		serializer.is_valid(raise_exception=True)
		counts = serializer.save()
		record_event(
			shop=shop,
			actor=request.user,
			event_type="sales_returns.synced",
			entity_type="sales_returns",
			metadata=counts,
		)
		return response.Response(
			{"synced": counts, **self._snapshot(shop)},
			status=status.HTTP_200_OK,
		)

	@staticmethod
	def _snapshot(shop):
		return {
			"returns": SalesReturnOutputSerializer(
				SalesReturn.objects.filter(shop=shop).select_related("sale", "staff"),
				many=True,
			).data,
			"items": SalesReturnItemOutputSerializer(
				SalesReturnItem.objects.filter(shop=shop).select_related(
					"return_record",
					"sale_item",
					"product_variant",
				),
				many=True,
			).data,
		}
