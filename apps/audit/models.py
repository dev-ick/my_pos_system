from django.conf import settings
from django.db import models


class AuditEvent(models.Model):
	shop = models.ForeignKey(
		"shops.Shop",
		on_delete=models.CASCADE,
		related_name="audit_events",
	)
	actor = models.ForeignKey(
		settings.AUTH_USER_MODEL,
		on_delete=models.SET_NULL,
		null=True,
		blank=True,
		related_name="audit_events",
	)
	event_type = models.CharField(max_length=80)
	entity_type = models.CharField(max_length=80)
	entity_client_id = models.UUIDField(null=True, blank=True)
	metadata = models.JSONField(default=dict)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		ordering = ["-created_at", "-id"]

	def __str__(self):
		return f"{self.shop_id}:{self.event_type}:{self.entity_type}"
