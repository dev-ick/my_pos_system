from rest_framework import permissions, response
from rest_framework.exceptions import NotFound
from rest_framework.views import APIView

from apps.accounts.permissions import OWNER_MANAGER_ROLES, ShopRolePermission

from .models import AuditEvent


class AuditEventView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"GET": OWNER_MANAGER_ROLES}

	def get(self, request):
		shop = request.user.shop
		if shop is None or not shop.is_active:
			raise NotFound("No active shop is attached to this account.")
		events = AuditEvent.objects.filter(shop=shop).select_related("actor")[:100]
		actor_email = request.query_params.get("actor_email")
		if actor_email:
			events = (
				AuditEvent.objects.filter(
					shop=shop,
					actor__email__iexact=actor_email.strip(),
				)
				.select_related("actor")
				.order_by("-created_at", "-id")[:100]
			)
		return response.Response(
			{
				"events": [
					{
						"id": event.pk,
						"event_type": event.event_type,
						"entity_type": event.entity_type,
						"entity_id": event.entity_client_id,
						"metadata": event.metadata,
						"actor_email": event.actor.email if event.actor else None,
						"created_at": event.created_at,
					}
					for event in events
				]
			}
		)
