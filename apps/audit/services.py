from apps.accounts.models import User
from apps.shops.models import Shop

from .models import AuditEvent


def record_event(
    *,
    shop: Shop,
    event_type: str,
    entity_type: str,
    actor: User | None = None,
    entity_client_id=None,
    metadata: dict | None = None,
) -> AuditEvent:
    if actor is not None and actor.shop_id != shop.pk and not actor.is_superuser:
        raise ValueError("An audit actor must belong to the event's shop.")
    return AuditEvent.objects.create(
        shop=shop,
        actor=actor,
        event_type=event_type,
        entity_type=entity_type,
        entity_client_id=entity_client_id,
        metadata=metadata or {},
    )