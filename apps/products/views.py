import hashlib
import time

from django.conf import settings
from rest_framework import permissions, response, status
from django.db import IntegrityError, transaction
from django.utils import timezone
import uuid

from rest_framework.exceptions import (
	APIException,
	NotFound,
	PermissionDenied,
	ValidationError,
)
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.accounts.permissions import (
	OWNER_MANAGER_ROLES,
	SHOP_ROLES,
	ShopRolePermission,
)
from apps.inventory.models import StockMovement, VariantInventory

from .models import (
	Brand,
	PackagingType,
	Product,
	ProductBarcode,
	ProductAdditionRequest,
	ProductType,
	ProductVariant,
	VariantPrice,
)
from .serializers import (
	BrandOutputSerializer,
	CatalogSyncSerializer,
	PackagingTypeOutputSerializer,
	ProductBarcodeOutputSerializer,
	ProductOutputSerializer,
	ProductTypeOutputSerializer,
	ProductVariantOutputSerializer,
	ProductAdditionRequestCreateSerializer,
	ProductAdditionRequestOutputSerializer,
	ProductAdditionRequestReviewSerializer,
	VariantPriceOutputSerializer,
)


class CloudinaryConfigurationError(APIException):
	status_code = status.HTTP_503_SERVICE_UNAVAILABLE
	default_detail = "Cloudinary image uploads are not configured on the server."
	default_code = "cloudinary_not_configured"


class ProductAdditionRequestView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        self._require_owner(request)
        requests = ProductAdditionRequest.objects.filter(
            shop=request.user.shop,
            status=ProductAdditionRequest.Status.PENDING,
        ).select_related("requested_by")
        return response.Response(
            {"requests": ProductAdditionRequestOutputSerializer(requests, many=True).data}
        )

    def post(self, request):
        if request.user.role != "CASHIER":
            raise PermissionDenied("Only cashiers can submit product requests.")
        serializer = ProductAdditionRequestCreateSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        product_request = serializer.save()
        return response.Response(
            ProductAdditionRequestOutputSerializer(product_request).data,
            status=status.HTTP_201_CREATED,
        )

    def patch(self, request, request_id):
        owner = self._require_owner(request)
        product_request = ProductAdditionRequest.objects.filter(
            shop=owner.shop,
            pk=request_id,
            status=ProductAdditionRequest.Status.PENDING,
        ).first()
        if product_request is None:
            raise NotFound("This product request is no longer pending.")
        serializer = ProductAdditionRequestReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        if values["action"] == "approve":
            self._approve(product_request, owner, values)
        else:
            product_request.status = ProductAdditionRequest.Status.REJECTED
            product_request.reviewed_by = owner
            product_request.reviewed_at = timezone.now()
            product_request.save(
                update_fields=["status", "reviewed_by", "reviewed_at"]
            )
            record_event(
                shop=product_request.shop,
                actor=owner,
                event_type="product.cashier_request_rejected",
                entity_type="product_request",
                metadata={"request_id": product_request.pk},
            )
        return response.Response(
            ProductAdditionRequestOutputSerializer(product_request).data
        )

    @staticmethod
    def _require_owner(request):
        if request.user.role != "OWNER":
            raise PermissionDenied("Only the shop owner can review product requests.")
        if request.user.shop is None or not request.user.shop.is_active:
            raise NotFound("No active shop is attached to this account.")
        return request.user

    @staticmethod
    def _approve(product_request, owner, values):
        details = product_request.details
        shop = product_request.shop
        now = timezone.now()
        sales_type = values["sales_type"]
        stock_source = None
        if sales_type == "MEASURED_POUR":
            stock_source = ProductVariant.objects.filter(
                shop=shop,
                client_id=values["stock_source_variant_id"],
                product__is_active=True,
                product__deleted_at__isnull=True,
                is_active=True,
                deleted_at__isnull=True,
            ).first()
            if stock_source is None:
                raise ValidationError(
                    {"stock_source_variant_id": "Choose an active packaged item in this shop."}
                )
            source_attributes = stock_source.attributes_json or {}
            if not isinstance(source_attributes, dict):
                raise ValidationError(
                    {"stock_source_variant_id": "The stock source configuration is invalid."}
                )
            if (
                source_attributes.get("sales_type", "PACKAGED") != "PACKAGED"
                or not stock_source.size_milli_units
            ):
                raise ValidationError(
                    {"stock_source_variant_id": "The stock source must be a packaged item with a volume."}
                )
            if values["size_milli_units"] > stock_source.size_milli_units:
                raise ValidationError(
                    {"size_milli_units": "Serving volume cannot exceed the source package volume."}
                )
        try:
            with transaction.atomic():
                product_type = None
                for category_name in details["product_type"].split(" > "):
                    category_name = category_name.strip()
                    if not category_name:
                        raise ValidationError(
                            {"product_type": "The category path is invalid."}
                        )
                    product_type, _ = ProductType.objects.get_or_create(
                        shop=shop,
                        parent=product_type,
                        name=category_name,
                    )
                brand_name = details.get("brand", "").strip()
                brand = (
                    Brand.objects.get_or_create(shop=shop, name=brand_name)[0]
                    if brand_name
                    else None
                )
                packaging_name = details.get("packaging_type", "").strip()
                packaging = (
                    PackagingType.objects.get_or_create(
                        shop=shop,
                        name=packaging_name,
                    )[0]
                    if packaging_name
                    else None
                )
                product = Product.objects.create(
                    shop=shop,
                    brand=brand,
                    product_type=product_type,
                    name=details["name"],
                )
                variant = ProductVariant.objects.create(
                    shop=shop,
                    product=product,
                    sku=details.get("sku") or None,
                    size_milli_units=values.get("size_milli_units"),
                    size_unit=(
                        "ML"
                        if values.get("size_milli_units") is not None
                        else None
                    ),
                    packaging_type=packaging,
                    abv_basis_points=details.get("abv_basis_points"),
                    subtype=details.get("subtype") or None,
                    flavour=details.get("flavour") or None,
                    age_statement=details.get("age_statement") or None,
                    country_of_origin=details.get("country_of_origin") or None,
                    region=details.get("region") or None,
                    sweetness=details.get("sweetness") or None,
                    grape_variety=details.get("grape_variety") or None,
                    selling_unit=details.get("selling_unit", "PIECE"),
                    attributes_json={
                        "sales_type": sales_type,
                        **(
                            {
                                "serving_volume_milli_units": values["size_milli_units"],
                                "stock_source_variant_id": str(stock_source.client_id),
                            }
                            if stock_source is not None
                            else {}
                        ),
                    },
                )
                barcodes = list(dict.fromkeys(
                    value.strip() for value in details.get("barcodes", []) if value.strip()
                ))
                for index, barcode in enumerate(barcodes):
                    ProductBarcode.objects.create(
                        shop=shop,
                        product_variant=variant,
                        barcode=barcode,
                        is_primary=index == 0,
                    )
                VariantPrice.objects.create(
                    shop=shop,
                    product_variant=variant,
                    cost_price_cents=values["cost_price_cents"],
                    selling_price_cents=values["selling_price_cents"],
                    effective_from=now,
                )
                opening_stock = values["opening_stock_milli_units"]
                if sales_type != "MEASURED_POUR":
                    VariantInventory.objects.create(
                        shop=shop,
                        client_id=uuid.uuid4(),
                        product_variant=variant,
                        quantity_milli_units=opening_stock,
                        reorder_level_milli_units=values.get("reorder_level_milli_units", 0),
                    )
                    if opening_stock:
                        StockMovement.objects.create(
                            shop=shop,
                            client_id=uuid.uuid4(),
                            product_variant=variant,
                            transaction_type=StockMovement.TransactionType.OPENING_BALANCE,
                            quantity_milli_units=opening_stock,
                            quantity_before_milli_units=0,
                            quantity_after_milli_units=opening_stock,
                            note="Opening stock set during owner product approval.",
                            created_at=now,
                            updated_at=now,
                        )
                product_request.status = ProductAdditionRequest.Status.APPROVED
                product_request.reviewed_by = owner
                product_request.reviewed_at = now
                product_request.save(
                    update_fields=["status", "reviewed_by", "reviewed_at"]
                )
                record_event(
                    shop=shop,
                    actor=owner,
                    event_type="product.cashier_request_approved",
                    entity_type="product",
                    entity_client_id=product.client_id,
                    metadata={
                        "request_id": product_request.pk,
                        "product_variant_id": str(variant.client_id),
                    },
                )
        except IntegrityError as error:
            raise ValidationError(
                "The product barcode or SKU is already in use. Review the request details."
            ) from error


class ProductCatalogSyncView(APIView):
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
		serializer = CatalogSyncSerializer(
			data=request.data,
			context={"shop": shop},
		)
		serializer.is_valid(raise_exception=True)
		counts = serializer.save()
		record_event(
			shop=shop,
			actor=request.user,
			event_type="catalog.synced",
			entity_type="catalog",
			metadata=counts,
		)
		return response.Response(
			{"synced": counts, "catalog": self._snapshot(shop)},
			status=status.HTTP_200_OK,
		)

	def _shop(self, request):
		shop = request.user.shop
		if shop is None or not shop.is_active:
			raise NotFound("No active shop is attached to this account.")
		return shop

	def _snapshot(self, shop):
		return {
			"brands": BrandOutputSerializer(
				Brand.objects.filter(shop=shop), many=True
			).data,
			"product_types": ProductTypeOutputSerializer(
				ProductType.objects.filter(shop=shop).select_related("parent"),
				many=True,
			).data,
			"packaging_types": PackagingTypeOutputSerializer(
				PackagingType.objects.filter(shop=shop), many=True
			).data,
			"products": ProductOutputSerializer(
				Product.objects.filter(shop=shop).select_related("brand", "product_type"),
				many=True,
			).data,
			"variants": ProductVariantOutputSerializer(
				ProductVariant.objects.filter(shop=shop).select_related(
					"product",
					"packaging_type",
				),
				many=True,
			).data,
			"barcodes": ProductBarcodeOutputSerializer(
				ProductBarcode.objects.filter(shop=shop).select_related("product_variant"),
				many=True,
			).data,
			"prices": VariantPriceOutputSerializer(
				VariantPrice.objects.filter(shop=shop).select_related("product_variant"),
				many=True,
			).data,
		}


class ProductImageUploadSignatureView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"POST": OWNER_MANAGER_ROLES}

	def post(self, request):
		cloud_name = settings.CLOUDINARY_CLOUD_NAME
		api_key = settings.CLOUDINARY_API_KEY
		api_secret = settings.CLOUDINARY_API_SECRET
		if not cloud_name or not api_key or not api_secret:
			raise CloudinaryConfigurationError()

		shop = request.user.shop
		timestamp = int(time.time())
		folder = f"phone-pos/products/{shop.client_id}"
		signature_payload = f"folder={folder}&timestamp={timestamp}{api_secret}"
		signature = hashlib.sha1(signature_payload.encode("utf-8")).hexdigest()
		return response.Response(
			{
				"cloud_name": cloud_name,
				"api_key": api_key,
				"timestamp": timestamp,
				"folder": folder,
				"signature": signature,
			},
			status=status.HTTP_200_OK,
		)
