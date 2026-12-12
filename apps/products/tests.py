import hashlib
import uuid
from datetime import datetime, timezone

from django.test import override_settings
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shops.models import Shop
from apps.inventory.models import StockMovement, VariantInventory

from .models import (
	Brand,
	Product,
	ProductAdditionRequest,
	ProductBarcode,
	ProductType,
	ProductVariant,
	VariantPrice,
)

User = get_user_model()


class ProductCatalogSyncTests(APITestCase):
	def setUp(self):
		self.shop = Shop.objects.create(name="Shop A")
		self.other_shop = Shop.objects.create(name="Shop B")
		user = User.objects.create_user(
			username="owner@example.test",
			email="owner@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.OWNER,
			shop=self.shop,
		)
		self.client.force_authenticate(user)
		self.product_id = uuid.uuid4()
		self.brand_id = uuid.uuid4()
		self.type_id = uuid.uuid4()
		self.variant_id = uuid.uuid4()

	@override_settings(
		CLOUDINARY_CLOUD_NAME="jays-wines",
		CLOUDINARY_API_KEY="test-api-key",
		CLOUDINARY_API_SECRET="test-api-secret",
	)
	def test_image_upload_signature_is_scoped_to_the_owner_shop(self):
		result = self.client.post("/api/products/images/upload-signature/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["cloud_name"], "jays-wines")
		self.assertEqual(result.data["api_key"], "test-api-key")
		self.assertEqual(
			result.data["folder"],
			f"phone-pos/products/{self.shop.client_id}",
		)
		signature_payload = (
			f"folder={result.data['folder']}&timestamp={result.data['timestamp']}"
			"test-api-secret"
		)
		self.assertEqual(
			result.data["signature"],
			hashlib.sha1(signature_payload.encode("utf-8")).hexdigest(),
		)
		self.assertNotIn("api_secret", result.data)

	def test_image_upload_signature_is_not_available_to_cashiers(self):
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="test-password",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.client.force_authenticate(cashier)

		result = self.client.post("/api/products/images/upload-signature/")

		self.assertEqual(result.status_code, status.HTTP_403_FORBIDDEN)

	@override_settings(
		CLOUDINARY_CLOUD_NAME="",
		CLOUDINARY_API_KEY="",
		CLOUDINARY_API_SECRET="",
	)
	def test_image_upload_signature_reports_missing_cloudinary_configuration(self):
		result = self.client.post("/api/products/images/upload-signature/")

		self.assertEqual(result.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
		self.assertEqual(
			result.data["detail"],
			"Cloudinary image uploads are not configured on the server.",
		)

	def _payload(self, shop_id=None):
		return {
			"brands": [
				{
					"id": str(self.brand_id),
					"name": "Local Brand",
					"is_active": True,
				}
			],
			"product_types": [
				{
					"id": str(self.type_id),
					"name": "Spirits",
					"is_active": True,
				}
			],
			"packaging_types": [],
			"products": [
				{
					"id": str(self.product_id),
					"brand_id": str(self.brand_id),
					"product_type_id": str(self.type_id),
					"name": "Gin",
					"is_active": True,
				}
			],
			"variants": [
				{
					"id": str(self.variant_id),
					"product_id": str(self.product_id),
					"sku": "GIN-750",
					"size_milli_units": 750000,
					"size_unit": "ML",
					"is_active": True,
				}
			],
			"barcodes": [],
			"prices": [],
		}

	def test_sync_upserts_catalog_with_server_derived_shop(self):
		result = self.client.post(
			"/api/products/sync/",
			self._payload(),
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		product = Product.objects.get(client_id=self.product_id, shop=self.shop)
		variant = ProductVariant.objects.get(client_id=self.variant_id, shop=self.shop)
		self.assertEqual(product.brand.name, "Local Brand")
		self.assertEqual(product.product_type.name, "Spirits")
		self.assertEqual(variant.product, product)
		self.assertEqual(result.data["catalog"]["products"][0]["id"], str(self.product_id))

	def test_sync_is_idempotent_for_client_ids(self):
		first = self.client.post("/api/products/sync/", self._payload(), format="json")
		second = self.client.post("/api/products/sync/", self._payload(), format="json")

		self.assertEqual(first.status_code, status.HTTP_200_OK)
		self.assertEqual(second.status_code, status.HTTP_200_OK)
		self.assertEqual(Product.objects.filter(shop=self.shop).count(), 1)
		self.assertEqual(ProductVariant.objects.filter(shop=self.shop).count(), 1)

	def test_category_sync_resolves_parents_even_when_children_arrive_first(self):
		child_id = uuid.uuid4()
		payload = self._payload()
		payload["product_types"] = [
			{
				"id": str(child_id),
				"name": "Bourbon",
				"parent_id": str(self.type_id),
				"is_active": True,
			},
			{
				"id": str(self.type_id),
				"name": "Whiskey",
				"is_active": True,
			},
		]
		payload["products"][0]["product_type_id"] = str(child_id)

		result = self.client.post("/api/products/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		product = Product.objects.get(client_id=self.product_id, shop=self.shop)
		child = ProductType.objects.get(client_id=child_id, shop=self.shop)
		self.assertEqual(product.product_type, child)
		self.assertEqual(child.parent.client_id, self.type_id)

	def test_category_sync_reuses_existing_category_with_same_parent_and_name(self):
		server_root_id = uuid.uuid4()
		local_root_id = uuid.uuid4()
		child_id = uuid.uuid4()
		server_root = ProductType.objects.create(
			shop=self.shop,
			client_id=server_root_id,
			name="Wine",
		)
		payload = self._payload()
		payload["product_types"] = [
			{
				"id": str(child_id),
				"name": "Red Wine",
				"parent_id": str(local_root_id),
				"is_active": True,
			},
			{
				"id": str(local_root_id),
				"name": "Wine",
				"is_active": True,
			},
		]
		payload["products"][0]["product_type_id"] = str(child_id)

		result = self.client.post("/api/products/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			ProductType.objects.filter(shop=self.shop, parent__isnull=True, name="Wine").count(),
			1,
		)
		child = ProductType.objects.get(shop=self.shop, client_id=child_id)
		product = Product.objects.get(shop=self.shop, client_id=self.product_id)
		self.assertEqual(child.parent, server_root)
		self.assertEqual(product.product_type, child)

	def test_foreign_shop_reference_is_rejected(self):
		foreign_brand = Brand.objects.create(
			shop=self.other_shop,
			name="Foreign Brand",
		)
		payload = self._payload()
		payload["products"][0]["brand_id"] = str(foreign_brand.client_id)

		result = self.client.post("/api/products/sync/", payload, format="json")

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(Product.objects.filter(shop=self.shop).exists())

	def test_catalog_download_is_scoped_to_authenticated_shop(self):
		Product.objects.create(
			shop=self.other_shop,
			name="Other Shop Product",
		)

		result = self.client.get("/api/products/sync/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["products"], [])

	def test_stale_catalog_update_returns_conflict_without_overwriting(self):
		first = self.client.post(
			"/api/products/sync/",
			self._payload(),
			format="json",
		)
		payload = self._payload()
		payload["products"][0]["name"] = "Stale update"
		payload["products"][0]["updated_at"] = datetime(
			2020,
			1,
			1,
			tzinfo=timezone.utc,
		).isoformat()

		result = self.client.post("/api/products/sync/", payload, format="json")

		self.assertEqual(first.status_code, status.HTTP_200_OK)
		self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
		self.assertEqual(
			Product.objects.get(shop=self.shop, client_id=self.product_id).name,
			"Gin",
		)


class ProductAdditionRequestTests(APITestCase):
	def setUp(self):
		self.shop = Shop.objects.create(name="Shop A")
		self.owner = User.objects.create_user(
			username="owner@example.test",
			email="owner@example.test",
			password="Test-only-owner-password-123!",
			role=User.Role.OWNER,
			shop=self.shop,
		)
		self.cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="Test-only-cashier-password-123!",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		self.product_details = {
			"name": "Mango Juice",
			"barcodes": ["1234567890123"],
			"sku": "JUICE-MANGO",
			"product_type": "Non-Alcoholic",
			"brand": "Fresh",
			"subtype": "",
			"size_milli_units": 500000,
			"packaging_type": "PET Bottle",
			"abv_basis_points": 0,
			"flavour": "Mango",
			"selling_unit": "PIECE",
		}

	def test_cashier_can_submit_request_but_not_price_or_stock(self):
		self.client.force_authenticate(self.cashier)

		result = self.client.post(
			"/api/products/requests/",
			{"details": self.product_details},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_201_CREATED)
		request = ProductAdditionRequest.objects.get()
		self.assertEqual(request.requested_by, self.cashier)
		self.assertNotIn("selling_price_cents", request.details)
		self.assertNotIn("opening_stock_milli_units", request.details)

	def test_only_owner_can_list_and_review_requests(self):
		product_request = ProductAdditionRequest.objects.create(
			shop=self.shop,
			requested_by=self.cashier,
			details=self.product_details,
		)
		self.client.force_authenticate(self.cashier)

		list_result = self.client.get("/api/products/requests/")
		review_result = self.client.patch(
			f"/api/products/requests/{product_request.pk}/",
			{"action": "reject"},
			format="json",
		)

		self.assertEqual(list_result.status_code, status.HTTP_403_FORBIDDEN)
		self.assertEqual(review_result.status_code, status.HTTP_403_FORBIDDEN)
		self.assertEqual(product_request.status, ProductAdditionRequest.Status.PENDING)

	def test_owner_approval_creates_product_with_owner_price_and_opening_stock(self):
		product_request = ProductAdditionRequest.objects.create(
			shop=self.shop,
			requested_by=self.cashier,
			details=self.product_details,
		)
		self.client.force_authenticate(self.owner)

		result = self.client.patch(
			f"/api/products/requests/{product_request.pk}/",
			{
				"action": "approve",
				"sales_type": "PACKAGED",
				"size_milli_units": 500000,
				"cost_price_cents": 8000,
				"selling_price_cents": 12000,
				"opening_stock_milli_units": 5000,
				"reorder_level_milli_units": 1000,
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		product = Product.objects.get(shop=self.shop, name="Mango Juice")
		variant = ProductVariant.objects.get(shop=self.shop, product=product)
		price = VariantPrice.objects.get(shop=self.shop, product_variant=variant)
		balance = VariantInventory.objects.get(
			shop=self.shop,
			product_variant=variant,
		)
		movement = StockMovement.objects.get(
			shop=self.shop,
			product_variant=variant,
		)
		product_request.refresh_from_db()
		self.assertEqual(price.cost_price_cents, 8000)
		self.assertEqual(price.selling_price_cents, 12000)
		self.assertEqual(balance.quantity_milli_units, 5000)
		self.assertEqual(balance.reorder_level_milli_units, 1000)
		self.assertEqual(
			movement.transaction_type,
			StockMovement.TransactionType.OPENING_BALANCE,
		)
		self.assertEqual(
			ProductBarcode.objects.get(product_variant=variant).barcode,
			"1234567890123",
		)
		self.assertEqual(product_request.status, ProductAdditionRequest.Status.APPROVED)
		self.assertEqual(product_request.reviewed_by, self.owner)

	def test_duplicate_barcode_does_not_approve_or_create_partial_product(self):
		existing = Product.objects.create(shop=self.shop, name="Existing")
		variant = ProductVariant.objects.create(shop=self.shop, product=existing)
		ProductBarcode.objects.create(
			shop=self.shop,
			product_variant=variant,
			barcode="1234567890123",
		)
		product_request = ProductAdditionRequest.objects.create(
			shop=self.shop,
			requested_by=self.cashier,
			details=self.product_details,
		)
		self.client.force_authenticate(self.owner)

		result = self.client.patch(
			f"/api/products/requests/{product_request.pk}/",
			{
				"action": "approve",
				"sales_type": "PACKAGED",
				"size_milli_units": 500000,
				"cost_price_cents": 8000,
				"selling_price_cents": 12000,
				"opening_stock_milli_units": 0,
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		product_request.refresh_from_db()
		self.assertEqual(product_request.status, ProductAdditionRequest.Status.PENDING)
		self.assertEqual(Product.objects.filter(shop=self.shop).count(), 1)

	def test_owner_can_approve_measured_pour_against_packaged_stock(self):
		source_product = Product.objects.create(shop=self.shop, name="Gin")
		source_variant = ProductVariant.objects.create(
			shop=self.shop,
			product=source_product,
			size_milli_units=750000,
			size_unit="ML",
		)
		product_request = ProductAdditionRequest.objects.create(
			shop=self.shop,
			requested_by=self.cashier,
			details=self.product_details,
		)
		self.client.force_authenticate(self.owner)

		result = self.client.patch(
			f"/api/products/requests/{product_request.pk}/",
			{
				"action": "approve",
				"sales_type": "MEASURED_POUR",
				"size_milli_units": 30000,
				"stock_source_variant_id": str(source_variant.client_id),
				"cost_price_cents": 500,
				"selling_price_cents": 1000,
				"opening_stock_milli_units": 0,
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK, result.data)
		pour = ProductVariant.objects.get(
			shop=self.shop,
			product__name="Mango Juice",
		)
		self.assertEqual(pour.size_milli_units, 30000)
		self.assertEqual(
			pour.attributes_json,
			{
				"sales_type": "MEASURED_POUR",
				"serving_volume_milli_units": 30000,
				"stock_source_variant_id": str(source_variant.client_id),
			},
		)
		self.assertFalse(
			VariantInventory.objects.filter(
				shop=self.shop,
				product_variant=pour,
			).exists()
		)
		self.assertFalse(
			StockMovement.objects.filter(
				shop=self.shop,
				product_variant=pour,
			).exists()
		)

	def test_measured_pour_cannot_use_foreign_or_oversized_stock_source(self):
		foreign_product = Product.objects.create(
			shop=Shop.objects.create(name="Other shop"),
			name="Foreign Gin",
		)
		foreign_variant = ProductVariant.objects.create(
			shop=foreign_product.shop,
			product=foreign_product,
			size_milli_units=750000,
		)
		product_request = ProductAdditionRequest.objects.create(
			shop=self.shop,
			requested_by=self.cashier,
			details=self.product_details,
		)
		self.client.force_authenticate(self.owner)

		result = self.client.patch(
			f"/api/products/requests/{product_request.pk}/",
			{
				"action": "approve",
				"sales_type": "MEASURED_POUR",
				"size_milli_units": 30000,
				"stock_source_variant_id": str(foreign_variant.client_id),
				"cost_price_cents": 500,
				"selling_price_cents": 1000,
				"opening_stock_milli_units": 0,
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(Product.objects.filter(shop=self.shop, name="Mango Juice").exists())

# Create your tests here.
