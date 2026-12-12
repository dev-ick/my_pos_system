from django.contrib.auth import get_user_model
from rest_framework import generics
from rest_framework.exceptions import NotFound

from apps.audit.services import record_event
from apps.accounts.permissions import OWNER_MANAGER_ROLES, SHOP_ROLES, ShopRolePermission

from .serializers import CurrentShopSerializer

User = get_user_model()


class CurrentShopView(generics.RetrieveUpdateAPIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {
		"GET": SHOP_ROLES,
		"PATCH": {User.Role.OWNER},
	}
	serializer_class = CurrentShopSerializer
	http_method_names = ["get", "patch", "head", "options"]

	def get_object(self):
		shop = self.request.user.shop
		if shop is None or not shop.is_active:
			raise NotFound("No active shop is attached to this account.")
		return shop

	def perform_update(self, serializer):
		shop = serializer.save()
		record_event(
			shop=shop,
			actor=self.request.user,
			event_type="shop.updated",
			entity_type="shop",
			entity_client_id=shop.client_id,
		)
