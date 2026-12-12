from datetime import datetime, timedelta, timezone
import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase
from django.utils import timezone as django_timezone

from apps.expenses.models import Expense
from apps.inventory.models import VariantInventory
from apps.payments.models import Payment
from apps.products.models import Product, ProductType, ProductVariant
from apps.sales.models import Sale, SaleItem, SalesReturn, SalesReturnItem
from apps.shops.models import Shop

User = get_user_model()


class ShopSummaryReportTests(APITestCase):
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
		self.timestamp = datetime.now(timezone.utc)

	def test_report_is_limited_to_authenticated_shop(self):
		Sale.objects.create(
			shop=self.other_shop,
			client_id=uuid.uuid4(),
			subtotal_cents=10000,
			total_cents=10000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		Sale.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			subtotal_cents=6000,
			discount_cents=1000,
			total_cents=5000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)

		result = self.client.get("/api/reports/summary/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["sales_count"], 1)
		self.assertEqual(result.data["sales_total_cents"], 5000)
		self.assertEqual(result.data["discount_total_cents"], 1000)

	def test_report_rejects_invalid_date_range(self):
		result = self.client.get(
			"/api/reports/summary/?from=2026-10-02&to=2026-10-01"
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)

	def test_report_includes_daily_sales_products_and_payment_methods(self):
		sale = Sale.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			subtotal_cents=6000,
			discount_cents=1000,
			total_cents=5000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		SaleItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			product_name_snapshot="Orange Juice",
			variant_name_snapshot="1L",
			quantity_milli_units=3000,
			unit_price_cents=1000,
			discount_cents=0,
			subtotal_cents=1000,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		SaleItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			product_name_snapshot="Mineral Water",
			variant_name_snapshot="500ml",
			quantity_milli_units=2000,
			unit_price_cents=3000,
			discount_cents=1000,
			subtotal_cents=5000,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		Payment.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			amount_cents=5000,
			method=Payment.Method.CASH,
			status=Payment.Status.COMPLETED,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		report_date = self.timestamp.date().isoformat()

		result = self.client.get(
			f"/api/reports/summary/?from={report_date}&to={report_date}"
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			result.data["daily_sales"],
			[{
				"date": report_date,
				"amount_cents": 5000,
				"sales_count": 1,
			}],
		)
		self.assertEqual(
			result.data["top_products"],
			[
				{
					"name": "Orange Juice",
					"variant": "1L",
					"selling_unit": "PIECE",
					"image_url": None,
					"quantity_milli_units": 3000,
					"revenue_cents": 1000,
				},
				{
					"name": "Mineral Water",
					"variant": "500ml",
					"selling_unit": "PIECE",
					"image_url": None,
					"quantity_milli_units": 2000,
					"revenue_cents": 5000,
				},
			],
		)
		self.assertEqual(
			result.data["payment_methods"],
			[{"method": Payment.Method.CASH, "count": 1, "amount_cents": 5000}],
		)

	def test_report_includes_category_type_product_and_bottle_size_breakdowns(self):
		root_type = ProductType.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="WINES",
		)
		middle_type = ProductType.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Still Wines",
			parent=root_type,
		)
		leaf_type = ProductType.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Red Dry Still Wine",
			parent=middle_type,
		)
		product = Product.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Current Product Name",
			product_type=leaf_type,
		)
		variant = ProductVariant.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			product=product,
			size_milli_units=750000,
			size_unit="ML",
			selling_unit="PIECE",
		)
		sale = Sale.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			subtotal_cents=5000,
			total_cents=5000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		SaleItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			product_variant=variant,
			product_name_snapshot="Old Snapshot Name",
			variant_name_snapshot="750 ml",
			quantity_milli_units=2000,
			unit_price_cents=2500,
			subtotal_cents=5000,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		report_date = self.timestamp.date().isoformat()

		result = self.client.get(
			f"/api/reports/summary/?from={report_date}&to={report_date}"
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			result.data["sales_by_category"],
			[{
				"name": "WINES",
				"quantity_milli_units": 2000,
				"revenue_cents": 5000,
			}],
		)
		self.assertEqual(
			result.data["sales_by_type"],
			[{
				"name": "Red Dry Still Wine",
				"quantity_milli_units": 2000,
				"revenue_cents": 5000,
			}],
		)
		self.assertEqual(result.data["sales_by_product"][0]["name"], "Current Product Name")
		self.assertEqual(result.data["sales_by_volume"][0]["name"], "750 ml")
		self.assertEqual(
			result.data["sales_by_volume"][0]["quantity_milli_units"],
			2000,
		)

	def test_report_includes_tracked_profit_and_restock_recommendations(self):
		product = Product.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Mineral Water",
		)
		variant = ProductVariant.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			product=product,
			size_milli_units=500000,
			size_unit="ML",
			selling_unit="PIECE",
		)
		VariantInventory.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			product_variant=variant,
			quantity_milli_units=1000,
			reorder_level_milli_units=2000,
		)
		sale = Sale.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			subtotal_cents=2000,
			total_cents=2000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		SaleItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			product_variant=variant,
			product_name_snapshot="Mineral Water",
			variant_name_snapshot="500 ML",
			quantity_milli_units=1000,
			unit_price_cents=2000,
			unit_cost_cents=1000,
			subtotal_cents=2000,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		sale_item = sale.items.get()
		return_record = SalesReturn.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			refund_amount_cents=200,
			refund_method=SalesReturn.RefundMethod.CASH,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		SalesReturnItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			return_record=return_record,
			sale_item=sale_item,
			product_variant=variant,
			quantity_milli_units=100,
			refund_amount_cents=200,
			restocked=True,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		Payment.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			amount_cents=2000,
			method=Payment.Method.CASH,
			status=Payment.Status.COMPLETED,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		Expense.objects.create(
			shop=self.shop,
			title="Transport",
			category="Transport",
			amount_cents=300,
			payment_method=Expense.PaymentMethod.CASH,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		report_date = self.timestamp.date().isoformat()

		result = self.client.get(
			f"/api/reports/summary/?from={report_date}&to={report_date}"
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			result.data["tracked_profit"],
			{
				"amount_cents": 600,
				"tracked_sales_cents": 2000,
				"tracked_refunds_cents": 200,
				"cogs_cents": 1000,
				"returned_cogs_cents": 100,
				"expenses_cents": 300,
				"eligible_sales_count": 1,
				"excluded_sales_count": 0,
				"missing_cost_lines": 0,
			},
		)
		self.assertEqual(
			result.data["inventory_recommendations"][0],
			{
				"product_variant_id": str(variant.client_id),
				"name": "Mineral Water",
				"image_url": None,
				"variant": "500 ML",
				"selling_unit": "PIECE",
				"quantity_milli_units": 1000,
				"reorder_level_milli_units": 2000,
				"average_daily_quantity_milli_units": 32,
				"days_of_cover": 31.1,
				"suggested_quantity_milli_units": 1000,
				"sales_trend": "rising",
				"history_days": 1,
				"limited_sales_history": True,
				"reason": "below_reorder",
			},
		)
		self.assertEqual(result.data["previous_period"]["sales_count"], 0)
		self.assertEqual(
			result.data["previous_period"]["tracked_profit"]["amount_cents"],
			0,
		)
		self.assertEqual(result.data["slow_movers"], [])

	def test_report_compares_tracked_profit_with_equal_length_previous_period(self):
		current_date = self.timestamp.date()
		previous_date = current_date - timedelta(days=1)
		for sale_date, total_cents, cost_cents in (
			(current_date, 6000, 2000),
			(previous_date, 4000, 1000),
		):
			sale_time = datetime.combine(
				sale_date,
				datetime.min.time(),
				tzinfo=timezone.utc,
			)
			sale = Sale.objects.create(
				shop=self.shop,
				client_id=uuid.uuid4(),
				subtotal_cents=total_cents,
				total_cents=total_cents,
				status=Sale.Status.COMPLETED,
				payment_status=Sale.PaymentStatus.PAID,
				created_at=sale_time,
				updated_at=sale_time,
			)
			SaleItem.objects.create(
				shop=self.shop,
				client_id=uuid.uuid4(),
				sale=sale,
				product_name_snapshot="Tracked Product",
				variant_name_snapshot="Standard",
				quantity_milli_units=1000,
				unit_price_cents=total_cents,
				unit_cost_cents=cost_cents,
				subtotal_cents=total_cents,
				created_at=sale_time,
				updated_at=sale_time,
			)

		report_date = current_date.isoformat()
		result = self.client.get(
			f"/api/reports/summary/?from={report_date}&to={report_date}"
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["tracked_profit"]["amount_cents"], 4000)
		self.assertEqual(
			result.data["previous_period"]["tracked_profit"]["amount_cents"],
			3000,
		)
		self.assertEqual(
			result.data["previous_period"]["from"],
			previous_date.isoformat(),
		)
		self.assertEqual(
			result.data["previous_period"]["to"],
			previous_date.isoformat(),
		)

	def test_report_compares_month_to_date_tracked_profit_with_prior_month(self):
		today = django_timezone.localdate()
		current_month_start_date = today.replace(day=1)
		previous_month_end_date = current_month_start_date - timedelta(days=1)
		previous_month_start_date = previous_month_end_date.replace(day=1)
		previous_sale_date = previous_month_start_date + timedelta(
			days=min(2, today.day - 1)
		)
		previous_sale_time = django_timezone.make_aware(
			datetime.combine(previous_sale_date, datetime.min.time())
		)

		for sale_time, amount, unit_cost in (
			(self.timestamp, 10000, 4000),
			(previous_sale_time, 8000, 3000),
		):
			sale = Sale.objects.create(
				shop=self.shop,
				client_id=uuid.uuid4(),
				subtotal_cents=amount,
				total_cents=amount,
				status=Sale.Status.COMPLETED,
				payment_status=Sale.PaymentStatus.PAID,
				created_at=sale_time,
				updated_at=sale_time,
			)
			SaleItem.objects.create(
				shop=self.shop,
				client_id=uuid.uuid4(),
				sale=sale,
				product_name_snapshot="Tracked Product",
				variant_name_snapshot="Standard",
				quantity_milli_units=1000,
				unit_price_cents=amount,
				unit_cost_cents=unit_cost,
				subtotal_cents=amount,
				created_at=sale_time,
				updated_at=sale_time,
			)

		for expense_time, amount in (
			(self.timestamp, 1000),
			(previous_sale_time, 500),
		):
			Expense.objects.create(
				shop=self.shop,
				title="Operating expense",
				category="Transport",
				amount_cents=amount,
				payment_method=Expense.PaymentMethod.CASH,
				created_at=expense_time,
				updated_at=expense_time,
			)

		result = self.client.get("/api/reports/summary/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		comparison = result.data["tracked_profit_month_comparison"]
		self.assertEqual(comparison["current_month"]["amount_cents"], 5000)
		self.assertEqual(comparison["previous_month"]["amount_cents"], 4500)
		self.assertEqual(
			comparison["previous_month"]["to"],
			(
				previous_month_start_date
				+ timedelta(days=min(
					today.day,
					(previous_month_end_date - previous_month_start_date).days + 1,
				) - 1)
			).isoformat(),
		)

	def test_bottle_sizes_are_ranked_by_current_month_sales_and_include_month_trends(self):
		today = django_timezone.localdate()
		current_month_start = today.replace(day=1)
		previous_month_end = current_month_start - timedelta(days=1)
		previous_month_start = previous_month_end.replace(day=1)
		previous_sale_date = previous_month_start + timedelta(
			days=min(today.day - 1, (previous_month_end - previous_month_start).days)
		)
		product = Product.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Bottle Size Test",
		)
		variants = {
			"750 ml": ProductVariant.objects.create(
				shop=self.shop,
				client_id=uuid.uuid4(),
				product=product,
				size_milli_units=750000,
				size_unit="ML",
				selling_unit="PIECE",
			),
			"1 L": ProductVariant.objects.create(
				shop=self.shop,
				client_id=uuid.uuid4(),
				product=product,
				size_milli_units=1000000,
				size_unit="ML",
				selling_unit="PIECE",
			),
		}

		for sale_date, quantities in (
			(today, {"750 ml": 5000, "1 L": 2000}),
			(previous_sale_date, {"750 ml": 1000, "1 L": 4000}),
		):
			sale_time = django_timezone.make_aware(
				datetime.combine(sale_date, datetime.min.time())
			)
			for size_name, quantity in quantities.items():
				sale = Sale.objects.create(
					shop=self.shop,
					client_id=uuid.uuid4(),
					subtotal_cents=10000,
					total_cents=10000,
					status=Sale.Status.COMPLETED,
					payment_status=Sale.PaymentStatus.PAID,
					created_at=sale_time,
					updated_at=sale_time,
				)
				SaleItem.objects.create(
					shop=self.shop,
					client_id=uuid.uuid4(),
					sale=sale,
					product_variant=variants[size_name],
					product_name_snapshot="Bottle Size Test",
					variant_name_snapshot=size_name,
					quantity_milli_units=quantity,
					unit_price_cents=10000,
					subtotal_cents=10000,
					created_at=sale_time,
					updated_at=sale_time,
				)

		result = self.client.get("/api/reports/summary/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			result.data["sales_by_volume_month_comparison"],
			[
				{
					"name": "750 ml",
					"current_month_quantity_milli_units": 5000,
					"previous_month_quantity_milli_units": 1000,
				},
				{
					"name": "1 L",
					"current_month_quantity_milli_units": 2000,
					"previous_month_quantity_milli_units": 4000,
				},
			],
		)

	def test_restock_rounds_bottles_to_pieces_and_slow_movers_use_60_days(self):
		old_product = Product.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="Old Stock",
		)
		old_variant = ProductVariant.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			product=old_product,
			size_milli_units=750000,
			size_unit="ML",
			selling_unit="PIECE",
		)
		ProductVariant.objects.filter(pk=old_variant.pk).update(
			created_at=self.timestamp - timedelta(days=61),
		)
		VariantInventory.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			product_variant=old_variant,
			quantity_milli_units=2000,
			reorder_level_milli_units=0,
		)

		new_product = Product.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			name="New Stock",
		)
		new_variant = ProductVariant.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			product=new_product,
			size_milli_units=500000,
			size_unit="ML",
			selling_unit="PIECE",
		)
		VariantInventory.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			product_variant=new_variant,
			quantity_milli_units=0,
			reorder_level_milli_units=1501,
		)

		result = self.client.get("/api/reports/summary/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		recommendation = next(
			row
			for row in result.data["inventory_recommendations"]
			if row["name"] == "New Stock"
		)
		self.assertEqual(recommendation["suggested_quantity_milli_units"], 2000)
		slow_mover_names = {row["name"] for row in result.data["slow_movers"]}
		self.assertIn("Old Stock", slow_mover_names)
		self.assertNotIn("New Stock", slow_mover_names)

	def test_profit_excludes_sales_with_missing_cost_snapshots(self):
		sale = Sale.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			subtotal_cents=5000,
			total_cents=5000,
			status=Sale.Status.COMPLETED,
			payment_status=Sale.PaymentStatus.PAID,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		SaleItem.objects.create(
			shop=self.shop,
			client_id=uuid.uuid4(),
			sale=sale,
			product_name_snapshot="Legacy Product",
			variant_name_snapshot="Legacy",
			quantity_milli_units=1000,
			unit_price_cents=5000,
			unit_cost_cents=None,
			subtotal_cents=5000,
			created_at=self.timestamp,
			updated_at=self.timestamp,
		)
		report_date = self.timestamp.date().isoformat()

		result = self.client.get(
			f"/api/reports/summary/?from={report_date}&to={report_date}"
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["tracked_profit"]["amount_cents"], 0)
		self.assertEqual(result.data["tracked_profit"]["eligible_sales_count"], 0)
		self.assertEqual(result.data["tracked_profit"]["excluded_sales_count"], 1)
		self.assertEqual(result.data["tracked_profit"]["missing_cost_lines"], 1)

	def test_report_requires_authentication(self):
		self.client.force_authenticate(user=None)

		result = self.client.get("/api/reports/summary/")

		self.assertEqual(result.status_code, status.HTTP_401_UNAUTHORIZED)

# Create your tests here.
