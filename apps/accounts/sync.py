from django.db import transaction
from rest_framework.exceptions import APIException


class SyncConflict(APIException):
    status_code = 409
    default_detail = (
        "This record changed on another device. Sync the latest data and retry."
    )
    default_code = "sync_conflict"


def versioned_update_or_create(
    model,
    *,
    shop,
    client_id,
    defaults,
    updated_at=None,
    lookup=None,
    create_defaults=None,
):
    filters = {"shop": shop, **(lookup or {"client_id": client_id})}
    existing = model.objects.select_for_update().filter(**filters).first()
    if existing is not None:
        changed = any(
            getattr(existing, field) != value
            for field, value in defaults.items()
            if field != "updated_at"
        )
        if not changed:
            return existing, False
        if updated_at is not None and updated_at <= existing.updated_at:
            raise SyncConflict()

    with transaction.atomic():
        create_values = {**defaults, **(create_defaults or {})}
        return model.objects.update_or_create(
            **filters,
            defaults=defaults,
            create_defaults=create_values,
        )
