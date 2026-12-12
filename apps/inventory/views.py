from django.db import transaction
import uuid
from django.utils import timezone
from rest_framework import permissions, response, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.accounts.permissions import SHOP_ROLES, ShopRolePermission
from apps.products.models import ProductVariant, VariantPrice
from apps.purchases.models import Purchase, PurchaseItem, Supplier
from apps.purchases.serializers import PurchaseItemOutputSerializer, PurchaseOutputSerializer
from apps.shops.models import Shop

from .models import RestockRequest, StockMovement, VariantInventory
from .serializers import (
	InventoryOutputSerializer,
	InventorySyncSerializer,
	RestockRequestBatchCreateSerializer,
	RestockRequestOutputSerializer,
	StockMovementOutputSerializer,
)


class RestockRequestView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @staticmethod
    def _require_owner_shop(request):
        if request.user.role != "OWNER":
            raise PermissionDenied(
                "Only the shop owner can review restock requests."
            )
        return InventorySyncView._shop(request)

    @staticmethod
    def _require_cashier_shop(request):
        if request.user.role != "CASHIER":
            raise PermissionDenied("Only cashiers can request a restock.")
        return InventorySyncView._shop(request)

    def get(self, request):
        shop = self._require_owner_shop(request)
        requests = RestockRequest.objects.filter(
            shop=shop,
            status=RestockRequest.Status.PENDING,
        ).select_related(
            "product_variant__product",
            "requested_by",
            "order_purchase",
            "order_item",
        )
        return response.Response(
            {
                "requests": RestockRequestOutputSerializer(
                    requests,
                    many=True,
                ).data
            }
        )

    def post(self, request):
        shop = self._require_cashier_shop(request)
        payload = request.data
        if "items" not in payload:
            batch_id = payload.get("batch_id")
            payload = {"items": [payload]}
            if batch_id is not None:
                payload["batch_id"] = batch_id
        serializer = RestockRequestBatchCreateSerializer(
            data=payload,
            context={"shop": shop, "request": request},
        )
        serializer.is_valid(raise_exception=True)
        created = True
        with transaction.atomic():
            Shop.objects.select_for_update().get(pk=shop.pk)
            batch_id = serializer.validated_data.get("batch_id")
            requests = []
            if batch_id is not None:
                requests = list(
                    RestockRequest.objects.filter(
                        shop=shop,
                        batch_id=batch_id,
                    ).select_related("product_variant")
                )
            if requests:
                incoming = {
                    item["product_variant_id"]: (
                        item["quantity_milli_units"],
                        item.get("note", "").strip(),
                    )
                    for item in serializer.validated_data["items"]
                }
                existing = {
                    item.product_variant.client_id: (
                        item.quantity_milli_units,
                        item.note,
                    )
                    for item in requests
                }
                if (
                    any(item.requested_by_id != request.user.pk for item in requests)
                    or incoming != existing
                ):
                    raise ValidationError(
                        {"batch_id": "This request batch ID is already in use."}
                    )
                created = False
            else:
                batch_id, requests = serializer.save()
        if created:
            for restock_request in requests:
                record_event(
                    shop=shop,
                    actor=request.user,
                    event_type="inventory.restock_requested",
                    entity_type="restock_request",
                    metadata={
                        "request_id": restock_request.pk,
                        "batch_id": str(batch_id),
                        "product_variant_id": str(
                            restock_request.product_variant.client_id
                        ),
                        "quantity_milli_units": restock_request.quantity_milli_units,
                    },
                )
        return response.Response(
            {
                "batch_id": str(batch_id),
                "requests": RestockRequestOutputSerializer(
                    requests,
                    many=True,
                ).data,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    def patch(self, request, request_id):
        shop = self._require_owner_shop(request)
        action = request.data.get("action")
        if action not in {"approve", "reject"}:
            raise ValidationError({"action": "Choose approve or reject."})
        if action == "approve":
            raise ValidationError(
                {"action": "Approve requests together using the batch approval endpoint."}
            )
        with transaction.atomic():
            restock_request = (
                RestockRequest.objects.select_for_update()
                .filter(
                    shop=shop,
                    pk=request_id,
                    status=RestockRequest.Status.PENDING,
                )
                .select_related("product_variant")
                .first()
            )
            if restock_request is None:
                raise NotFound("This restock request is no longer pending.")
            restock_request.status = RestockRequest.Status.REJECTED
            restock_request.reviewed_by = request.user
            restock_request.reviewed_at = timezone.now()
            restock_request.save(
                update_fields=["status", "reviewed_by", "reviewed_at"]
            )
            record_event(
                shop=shop,
                actor=request.user,
                event_type="inventory.restock_rejected",
                entity_type="restock_request",
                metadata={"request_id": restock_request.pk},
            )
        return response.Response(
            RestockRequestOutputSerializer(restock_request).data
        )

    def post_approval(self, request):
        shop = self._require_owner_shop(request)
        request_ids = request.data.get("request_ids")
        supplier_id = request.data.get("supplier_id")
        if (
            not isinstance(request_ids, list)
            or not request_ids
            or any(not isinstance(value, int) for value in request_ids)
            or len(request_ids) != len(set(request_ids))
        ):
            raise ValidationError(
                {"request_ids": "Select one or more unique request IDs."}
            )
        try:
            supplier_id = uuid.UUID(str(supplier_id))
        except (ValueError, TypeError, AttributeError) as error:
            raise ValidationError({"supplier_id": "Choose a valid supplier."}) from error

        with transaction.atomic():
            Shop.objects.select_for_update().get(pk=shop.pk)
            supplier = Supplier.objects.filter(
                shop=shop,
                client_id=supplier_id,
                is_active=True,
                deleted_at__isnull=True,
            ).first()
            if supplier is None:
                raise ValidationError(
                    {"supplier_id": "Choose an active supplier in this shop."}
                )
            selected = list(
                RestockRequest.objects.select_for_update()
                .filter(
                    shop=shop,
                    pk__in=request_ids,
                    status=RestockRequest.Status.PENDING,
                )
                .select_related("product_variant")
            )
            if len(selected) != len(request_ids):
                raise NotFound("One or more requests are no longer pending.")

            variant_ids = {item.product_variant_id for item in selected}
            pending = list(
                RestockRequest.objects.select_for_update()
                .filter(
                    shop=shop,
                    product_variant_id__in=variant_ids,
                    status=RestockRequest.Status.PENDING,
                )
                .select_related("product_variant")
                .order_by("pk")
            )
            purchase_by_id = {}
            item_by_variant = {}
            new_quantities = {}
            requests_by_variant = {}
            for item in pending:
                requests_by_variant.setdefault(item.product_variant_id, []).append(item)
            for variant_id, variant_requests in requests_by_variant.items():
                existing_request = next(
                    (
                        item
                        for item in RestockRequest.objects.filter(
                            shop=shop,
                            product_variant_id=variant_id,
                            status=RestockRequest.Status.APPROVED,
                            order_purchase__status=Purchase.Status.DRAFT,
                        )
                        .select_related("order_purchase", "order_item")
                        .order_by("pk")
                        if item.order_purchase_id and item.order_item_id
                    ),
                    None,
                )
                if existing_request is not None:
                    order = existing_request.order_purchase
                    order_item = existing_request.order_item
                    purchase_by_id[order.pk] = order
                    item_by_variant[variant_id] = order_item
                else:
                    new_quantities[variant_id] = sum(
                        row.quantity_milli_units for row in variant_requests
                    )

            if new_quantities:
                now = timezone.now()
                order = Purchase.objects.create(
                    shop=shop,
                    client_id=uuid.uuid4(),
                    supplier=supplier,
                    staff=None,
                    status=Purchase.Status.DRAFT,
                    invoice_reference=f"RESTOCK-{uuid.uuid4().hex[:8].upper()}",
                    total_cents=0,
                    created_at=now,
                    updated_at=now,
                )
                purchase_by_id[order.pk] = order
                for variant_id, quantity in new_quantities.items():
                    variant = ProductVariant.objects.get(pk=variant_id, shop=shop)
                    price = VariantPrice.objects.filter(
                        shop=shop,
                        product_variant=variant,
                        effective_until__isnull=True,
                        deleted_at__isnull=True,
                    ).first()
                    unit_price = price.cost_price_cents if price else 0
                    subtotal = quantity * unit_price // 1000
                    order_item = PurchaseItem.objects.create(
                        shop=shop,
                        client_id=uuid.uuid4(),
                        purchase=order,
                        product_variant=variant,
                        quantity_milli_units=quantity,
                        purchase_price_cents=unit_price,
                        subtotal_cents=subtotal,
                        created_at=now,
                        updated_at=now,
                    )
                    item_by_variant[variant_id] = order_item
                    order.total_cents += subtotal
                order.save(update_fields=["total_cents"])

            for variant_id, variant_requests in requests_by_variant.items():
                order_item = item_by_variant[variant_id]
                if variant_id not in new_quantities:
                    extra_quantity = sum(
                        row.quantity_milli_units for row in variant_requests
                    )
                    order_item.quantity_milli_units += extra_quantity
                    extra_subtotal = (
                        extra_quantity * order_item.purchase_price_cents // 1000
                    )
                    order_item.subtotal_cents += extra_subtotal
                    order_item.updated_at = timezone.now()
                    order_item.save(
                        update_fields=[
                            "quantity_milli_units",
                            "subtotal_cents",
                            "updated_at",
                        ]
                    )
                    order = order_item.purchase
                    order.total_cents += extra_subtotal
                    order.updated_at = order_item.updated_at
                    order.save(update_fields=["total_cents", "updated_at"])
                    purchase_by_id[order.pk] = order
                for item in variant_requests:
                    item.status = RestockRequest.Status.APPROVED
                    item.reviewed_by = request.user
                    item.reviewed_at = timezone.now()
                    item.order_purchase = order_item.purchase
                    item.order_item = order_item
                    item.save(
                        update_fields=[
                            "status",
                            "reviewed_by",
                            "reviewed_at",
                            "order_purchase",
                            "order_item",
                        ]
                    )
                    record_event(
                        shop=shop,
                        actor=request.user,
                        event_type="inventory.restock_approved",
                        entity_type="restock_request",
                        metadata={
                            "request_id": item.pk,
                            "order_id": str(order_item.purchase.client_id),
                            "order_item_id": str(order_item.client_id),
                        },
                    )

        orders = []
        for order in purchase_by_id.values():
            items = list(
                PurchaseItem.objects.filter(
                    shop=shop,
                    purchase=order,
                    deleted_at__isnull=True,
                ).select_related("purchase", "product_variant")
            )
            orders.append(
                {
                    "purchase": PurchaseOutputSerializer(order).data,
                    "items": PurchaseItemOutputSerializer(
                        items,
                        many=True,
                    ).data,
                }
            )
        return response.Response({"orders": orders})

class RestockRequestApprovalView(RestockRequestView):
    def post(self, request):
        return self.post_approval(request)


class InventorySyncView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"GET": SHOP_ROLES, "POST": SHOP_ROLES}

	def get(self, request):
		shop = self._shop(request)
		return response.Response(self._snapshot(shop))

	def post(self, request):
		shop = self._shop(request)
		serializer = InventorySyncSerializer(
			data=request.data,
			context={"shop": shop, "request": request},
		)
		serializer.is_valid(raise_exception=True)
		counts = serializer.save()
		record_event(
			shop=shop,
			actor=request.user,
			event_type="inventory.synced",
			entity_type="inventory",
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
			"balances": InventoryOutputSerializer(
				VariantInventory.objects.filter(shop=shop).select_related(
					"product_variant"
				),
				many=True,
			).data,
			"movements": StockMovementOutputSerializer(
				StockMovement.objects.filter(shop=shop).select_related(
					"product_variant"
				),
				many=True,
			).data,
		}
