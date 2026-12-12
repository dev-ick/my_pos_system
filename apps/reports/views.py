from datetime import datetime, time, timedelta

from django.db import models
from django.db.models import Count, Max, Q, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone
from rest_framework import response, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.views import APIView

from apps.accounts.permissions import OWNER_MANAGER_ROLES, ShopRolePermission
from apps.expenses.models import Expense
from apps.inventory.models import VariantInventory
from apps.payments.models import Payment
from apps.products.models import ProductType
from apps.sales.models import Sale, SaleItem, SalesReturn, SalesReturnItem


class ShopSummaryReportView(APIView):
	permission_classes = [ShopRolePermission]
	role_permissions = {"GET": OWNER_MANAGER_ROLES}

	def get(self, request):
		shop = request.user.shop
		if shop is None or not shop.is_active:
			raise NotFound("No active shop is attached to this account.")

		today = timezone.localdate()
		default_start = today - timedelta(days=29)
		start_date = self._date(request.query_params.get("from"), default_start)
		end_date = self._date(request.query_params.get("to"), today)
		if start_date > end_date:
			raise ValidationError({"from": "Start date must not follow end date."})

		start = timezone.make_aware(datetime.combine(start_date, time.min))
		end = timezone.make_aware(
			datetime.combine(end_date + timedelta(days=1), time.min)
		)
		period_days = (end_date - start_date).days + 1
		previous_start_date = start_date - timedelta(days=period_days)
		previous_start = timezone.make_aware(
			datetime.combine(previous_start_date, time.min)
		)
		sales = Sale.objects.filter(
			shop=shop,
			created_at__gte=start,
			created_at__lt=end,
			deleted_at__isnull=True,
			status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
		)
		payments = Payment.objects.filter(
			shop=shop,
			created_at__gte=start,
			created_at__lt=end,
			deleted_at__isnull=True,
			status=Payment.Status.COMPLETED,
		)
		refunds = SalesReturn.objects.filter(
			shop=shop,
			created_at__gte=start,
			created_at__lt=end,
			deleted_at__isnull=True,
		)
		previous_sales = Sale.objects.filter(
			shop=shop,
			created_at__gte=previous_start,
			created_at__lt=start,
			deleted_at__isnull=True,
			status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
		)
		previous_payments = Payment.objects.filter(
			shop=shop,
			created_at__gte=previous_start,
			created_at__lt=start,
			deleted_at__isnull=True,
			status=Payment.Status.COMPLETED,
		)
		previous_refunds = SalesReturn.objects.filter(
			shop=shop,
			created_at__gte=previous_start,
			created_at__lt=start,
			deleted_at__isnull=True,
		)
		sales_totals = sales.aggregate(
			count=Count("id"),
			gross_cents=Sum("total_cents"),
			discount_cents=Sum("discount_cents"),
		)
		paid_cents = payments.aggregate(total=Sum("amount_cents"))["total"] or 0
		refund_cents = refunds.aggregate(total=Sum("refund_amount_cents"))["total"] or 0
		previous_sales_totals = previous_sales.aggregate(
			count=Count("id"),
			total=Sum("total_cents"),
		)
		previous_paid_cents = previous_payments.aggregate(
			total=Sum("amount_cents")
		)["total"] or 0
		previous_refund_cents = previous_refunds.aggregate(
			total=Sum("refund_amount_cents")
		)["total"] or 0
		low_stock = VariantInventory.objects.filter(
			shop=shop,
			deleted_at__isnull=True,
			product_variant__shop=shop,
			product_variant__is_active=True,
			product_variant__deleted_at__isnull=True,
			product_variant__product__shop=shop,
			product_variant__product__is_active=True,
			product_variant__product__deleted_at__isnull=True,
			quantity_milli_units__lte=models.F("reorder_level_milli_units"),
		).count()
		payment_methods = list(
			payments.values("method")
			.annotate(count=Count("id"), amount_cents=Sum("amount_cents"))
			.order_by("method")
		)
		daily_sales = list(
			sales.annotate(day=TruncDate("created_at"))
			.values("day")
			.annotate(
				amount_cents=Sum("total_cents"),
				sales_count=Count("id"),
			)
			.order_by("day")
		)
		top_products = list(
			SaleItem.objects.filter(
				shop=shop,
				sale__in=sales,
				deleted_at__isnull=True,
				sale__deleted_at__isnull=True,
				sale__status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
			)
			.annotate(
				analytics_name=Coalesce(
					"product_variant__product__name",
					"product_name_snapshot",
				)
			)
			.values(
				"analytics_name",
				"variant_name_snapshot",
				"product_variant__selling_unit",
				"product_variant__product__image_url",
			)
			.annotate(
				quantity_milli_units=Sum("quantity_milli_units"),
				revenue_cents=Sum("subtotal_cents"),
			)
			.order_by("-quantity_milli_units", "-revenue_cents")
		)[:5]
		sales_breakdowns = self._sales_breakdowns(shop=shop, sales=sales)
		tracked_profit = self._tracked_profit_for_period(
			shop=shop,
			sales=sales,
			start=start,
			end=end,
		)
		previous_tracked_profit = self._tracked_profit_for_period(
			shop=shop,
			sales=previous_sales,
			start=previous_start,
			end=start,
		)
		current_month_start_date = today.replace(day=1)
		previous_month_end_date = current_month_start_date - timedelta(days=1)
		previous_month_start_date = previous_month_end_date.replace(day=1)
		current_month_days = (today - current_month_start_date).days + 1
		previous_month_days = min(
			current_month_days,
			(previous_month_end_date - previous_month_start_date).days + 1,
		)
		current_month_start = timezone.make_aware(
			datetime.combine(current_month_start_date, time.min)
		)
		current_month_end = timezone.make_aware(
			datetime.combine(today + timedelta(days=1), time.min)
		)
		previous_month_start = timezone.make_aware(
			datetime.combine(previous_month_start_date, time.min)
		)
		previous_month_end = timezone.make_aware(
			datetime.combine(
				previous_month_start_date + timedelta(days=previous_month_days),
				time.min,
			)
		)
		current_month_sales = Sale.objects.filter(
			shop=shop,
			created_at__gte=current_month_start,
			created_at__lt=current_month_end,
			deleted_at__isnull=True,
			status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
		)
		previous_month_sales = Sale.objects.filter(
			shop=shop,
			created_at__gte=previous_month_start,
			created_at__lt=previous_month_end,
			deleted_at__isnull=True,
			status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
		)
		current_month_volumes = self._sales_volume_breakdown(
			shop=shop,
			sales=current_month_sales,
		)
		previous_month_volumes = self._sales_volume_breakdown(
			shop=shop,
			sales=previous_month_sales,
		)
		previous_volume_quantities = {
			row["name"]: row["quantity_milli_units"]
			for row in previous_month_volumes
		}
		current_volume_quantities = {
			row["name"]: row["quantity_milli_units"]
			for row in current_month_volumes
		}
		sales_by_volume_month_comparison = [
			{
				"name": name,
				"current_month_quantity_milli_units": (
					current_volume_quantities.get(name, 0)
				),
				"previous_month_quantity_milli_units": (
					previous_volume_quantities.get(name, 0)
				),
			}
			for name in sorted(
				current_volume_quantities.keys() | previous_volume_quantities.keys(),
				key=lambda name: (
					-current_volume_quantities.get(name, 0),
					-previous_volume_quantities.get(name, 0),
					name.casefold(),
				),
			)
		]
		current_month_profit = self._tracked_profit_for_period(
			shop=shop,
			sales=current_month_sales,
			start=current_month_start,
			end=current_month_end,
		)
		previous_month_profit = self._tracked_profit_for_period(
			shop=shop,
			sales=previous_month_sales,
			start=previous_month_start,
			end=previous_month_end,
		)
		inventory_recommendations, slow_movers = self._inventory_insights(
			shop=shop,
			start=start,
			end=end,
			today=today,
		)

		return response.Response(
			{
				"from": start_date.isoformat(),
				"to": end_date.isoformat(),
				"sales_count": sales_totals["count"] or 0,
				"sales_total_cents": sales_totals["gross_cents"] or 0,
				"discount_total_cents": sales_totals["discount_cents"] or 0,
				"payments_total_cents": paid_cents,
				"refunds_total_cents": refund_cents,
				"net_collected_cents": paid_cents - refund_cents,
				"previous_period": {
					"from": previous_start_date.isoformat(),
					"to": (start_date - timedelta(days=1)).isoformat(),
					"sales_count": previous_sales_totals["count"] or 0,
					"sales_total_cents": previous_sales_totals["total"] or 0,
					"net_collected_cents": previous_paid_cents - previous_refund_cents,
					"tracked_profit": previous_tracked_profit,
				},
				"tracked_profit": {
					**tracked_profit,
				},
				"tracked_profit_month_comparison": {
					"current_month": {
						"from": current_month_start_date.isoformat(),
						"to": today.isoformat(),
						**current_month_profit,
					},
					"previous_month": {
						"from": previous_month_start_date.isoformat(),
						"to": (
							previous_month_start_date
							+ timedelta(days=previous_month_days - 1)
						).isoformat(),
						**previous_month_profit,
					},
				},
				"payment_methods": payment_methods,
				"daily_sales": [
					{
						"date": row["day"].isoformat(),
						"amount_cents": row["amount_cents"] or 0,
						"sales_count": row["sales_count"] or 0,
					}
					for row in daily_sales
				],
				"top_products": [
					{
						"name": row["analytics_name"],
						"variant": row["variant_name_snapshot"],
						"selling_unit": row["product_variant__selling_unit"] or "PIECE",
						"image_url": row["product_variant__product__image_url"],
						"quantity_milli_units": row["quantity_milli_units"] or 0,
						"revenue_cents": row["revenue_cents"] or 0,
					}
					for row in top_products
				],
				"sales_by_category": sales_breakdowns["categories"],
				"sales_by_type": sales_breakdowns["types"],
				"sales_by_product": sales_breakdowns["products"],
				"sales_by_volume": sales_breakdowns["volumes"],
				"sales_by_volume_month_comparison": (
					sales_by_volume_month_comparison
				),
				"low_stock_count": low_stock,
				"inventory_recommendations": inventory_recommendations,
				"slow_movers": slow_movers,
			},
			status=status.HTTP_200_OK,
		)

	@staticmethod
	def _tracked_profit_for_period(*, shop, sales, start, end):
		tracked_sales = sales.annotate(
			item_count=Count(
				"items",
				filter=Q(items__shop=shop, items__deleted_at__isnull=True),
			),
			missing_cost_count=Count(
				"items",
				filter=Q(
					items__shop=shop,
					items__deleted_at__isnull=True,
					items__unit_cost_cents__isnull=True,
				),
			),
		).filter(item_count__gt=0, missing_cost_count=0)
		tracked_sale_ids = list(tracked_sales.values_list("id", flat=True))
		tracked_sales_cents = tracked_sales.aggregate(
			total=Sum("total_cents")
		)["total"] or 0
		tracked_refunds_cents = SalesReturn.objects.filter(
			shop=shop,
			created_at__gte=start,
			created_at__lt=end,
			deleted_at__isnull=True,
			sale_id__in=tracked_sale_ids,
		).aggregate(total=Sum("refund_amount_cents"))["total"] or 0
		cost_rows = SaleItem.objects.filter(
			shop=shop,
			sale_id__in=tracked_sale_ids,
			deleted_at__isnull=True,
		).values_list("unit_cost_cents", "quantity_milli_units")
		cogs_cents = sum(
			(cost or 0) * quantity // 1000 for cost, quantity in cost_rows
		)
		return_cost_rows = SalesReturnItem.objects.filter(
			shop=shop,
			return_record__created_at__gte=start,
			return_record__created_at__lt=end,
			return_record__deleted_at__isnull=True,
			return_record__sale_id__in=tracked_sale_ids,
			restocked=True,
			deleted_at__isnull=True,
			sale_item__deleted_at__isnull=True,
		).values_list("sale_item__unit_cost_cents", "quantity_milli_units")
		returned_cogs_cents = sum(
			(cost or 0) * quantity // 1000
			for cost, quantity in return_cost_rows
		)
		expenses_cents = Expense.objects.filter(
			shop=shop,
			created_at__gte=start,
			created_at__lt=end,
			deleted_at__isnull=True,
		).aggregate(total=Sum("amount_cents"))["total"] or 0
		missing_cost_lines = SaleItem.objects.filter(
			shop=shop,
			sale__in=sales,
			deleted_at__isnull=True,
			unit_cost_cents__isnull=True,
		).count()
		return {
			"amount_cents": (
				tracked_sales_cents
				- tracked_refunds_cents
				- cogs_cents
				+ returned_cogs_cents
				- expenses_cents
			),
			"tracked_sales_cents": tracked_sales_cents,
			"tracked_refunds_cents": tracked_refunds_cents,
			"cogs_cents": cogs_cents,
			"returned_cogs_cents": returned_cogs_cents,
			"expenses_cents": expenses_cents,
			"eligible_sales_count": tracked_sales.count(),
			"excluded_sales_count": sales.count() - tracked_sales.count(),
			"missing_cost_lines": missing_cost_lines,
		}

	@staticmethod
	def _sales_breakdowns(*, shop, sales):
		type_nodes = {
			row["id"]: row
			for row in ProductType.objects.filter(shop=shop).values(
				"id",
				"name",
				"parent_id",
			)
		}
		type_paths = {}

		def path_for(type_id):
			if type_id is None:
				return []
			if type_id in type_paths:
				return type_paths[type_id]
			path = []
			seen = set()
			current_id = type_id
			while current_id in type_nodes and current_id not in seen:
				seen.add(current_id)
				node = type_nodes[current_id]
				path.append(node["name"])
				current_id = node["parent_id"]
			path.reverse()
			type_paths[type_id] = path
			return path

		rows = SaleItem.objects.filter(
			shop=shop,
			sale__in=sales,
			deleted_at__isnull=True,
			sale__deleted_at__isnull=True,
			sale__status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
		).values(
			"product_variant__product__product_type_id",
			"product_variant__product__name",
			"product_name_snapshot",
			"product_variant__selling_unit",
			"product_variant__size_milli_units",
			"product_variant__size_unit",
		).annotate(
			quantity_milli_units=Sum("quantity_milli_units"),
			revenue_cents=Sum("subtotal_cents"),
		)
		categories = {}
		types = {}
		products = {}
		volumes = {}

		def add_total(bucket, name, quantity, revenue):
			total = bucket.setdefault(
				name,
				{"name": name, "quantity_milli_units": 0, "revenue_cents": 0},
			)
			total["quantity_milli_units"] += quantity
			total["revenue_cents"] += revenue

		piece_units = {"PIECE", "PIECES", "PC", "PCS", "EACH"}
		volume_units = {"ML", "MILLILITRE", "MILLILITER", "L", "LITRE", "LITER"}
		for row in rows:
			quantity = row["quantity_milli_units"] or 0
			revenue = row["revenue_cents"] or 0
			product_name = (
				row["product_variant__product__name"]
				or row["product_name_snapshot"]
				or "Unnamed product"
			)
			category_path = path_for(
				row["product_variant__product__product_type_id"]
			)
			add_total(
				categories,
				category_path[0] if category_path else "Uncategorized",
				quantity,
				revenue,
			)
			add_total(
				types,
				category_path[-1] if category_path else "Uncategorized",
				quantity,
				revenue,
			)
			add_total(products, product_name, quantity, revenue)

			size_milli_units = row["product_variant__size_milli_units"]
			size_unit = (row["product_variant__size_unit"] or "").upper()
			selling_unit = (row["product_variant__selling_unit"] or "").upper()
			if (
				size_milli_units is None
				or size_milli_units <= 0
				or selling_unit not in piece_units
				or size_unit not in volume_units
			):
				continue
			size_ml = (size_milli_units + 500) // 1000
			if size_unit in {"L", "LITRE", "LITER"}:
				size_ml *= 1000
			size_name = (
				f"{size_ml // 1000} L"
				if size_ml >= 1000 and size_ml % 1000 == 0
				else f"{size_ml} ml"
			)
			add_total(volumes, size_name, quantity, revenue)

		def sorted_totals(bucket, limit=8):
			totals = sorted(
				bucket.values(),
				key=lambda row: (
					-row["revenue_cents"],
					-row["quantity_milli_units"],
					row["name"].casefold(),
				),
			)
			return totals if limit is None else totals[:limit]

		return {
			"categories": sorted_totals(categories, limit=None),
			"types": sorted_totals(types, limit=None),
			"products": sorted_totals(products),
			"volumes": sorted_totals(volumes),
		}

	@staticmethod
	def _sales_volume_breakdown(*, shop, sales):
		rows = SaleItem.objects.filter(
			shop=shop,
			sale__in=sales,
			deleted_at__isnull=True,
			sale__deleted_at__isnull=True,
			sale__status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
		).values(
			"product_variant__size_milli_units",
			"product_variant__size_unit",
			"product_variant__selling_unit",
		).annotate(quantity_milli_units=Sum("quantity_milli_units"))
		piece_units = {"PIECE", "PIECES", "PC", "PCS", "EACH"}
		volume_units = {"ML", "MILLILITRE", "MILLILITER", "L", "LITRE", "LITER"}
		quantities = {}
		for row in rows:
			size_milli_units = row["product_variant__size_milli_units"]
			size_unit = (row["product_variant__size_unit"] or "").upper()
			selling_unit = (row["product_variant__selling_unit"] or "").upper()
			if (
				size_milli_units is None
				or size_milli_units <= 0
				or selling_unit not in piece_units
				or size_unit not in volume_units
			):
				continue
			size_ml = (size_milli_units + 500) // 1000
			if size_unit in {"L", "LITRE", "LITER"}:
				size_ml *= 1000
			size_name = (
				f"{size_ml // 1000} L"
				if size_ml >= 1000 and size_ml % 1000 == 0
				else f"{size_ml} ml"
			)
			quantities[size_name] = (
				quantities.get(size_name, 0) + (row["quantity_milli_units"] or 0)
			)
		return [
			{"name": name, "quantity_milli_units": quantity}
			for name, quantity in sorted(
				quantities.items(),
				key=lambda item: (-item[1], item[0].casefold()),
			)
		]

	@staticmethod
	def _inventory_insights(*, shop, start, end, today):
		lookback_days = 28
		demand_start = timezone.make_aware(
			datetime.combine(today - timedelta(days=lookback_days - 1), time.min)
		)
		demand_end = timezone.make_aware(
			datetime.combine(today + timedelta(days=1), time.min)
		)
		recent_start = timezone.make_aware(
			datetime.combine(today - timedelta(days=13), time.min)
		)
		demand_sales = SaleItem.objects.filter(
			shop=shop,
			product_variant__isnull=False,
			product_variant__shop=shop,
			product_variant__product__shop=shop,
			deleted_at__isnull=True,
			sale__shop=shop,
			sale__created_at__gte=demand_start,
			sale__created_at__lt=demand_end,
			sale__deleted_at__isnull=True,
			sale__status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
		).values("product_variant_id").annotate(
			total_quantity_milli_units=Sum("quantity_milli_units"),
			recent_quantity_milli_units=Sum(
				"quantity_milli_units",
				filter=Q(sale__created_at__gte=recent_start),
			),
			previous_quantity_milli_units=Sum(
				"quantity_milli_units",
				filter=Q(sale__created_at__lt=recent_start),
			),
		)
		sold_by_variant = {
			row["product_variant_id"]: {
				"total": row["total_quantity_milli_units"] or 0,
				"recent": row["recent_quantity_milli_units"] or 0,
				"previous": row["previous_quantity_milli_units"] or 0,
			}
			for row in demand_sales
		}
		restocked_returns = SalesReturnItem.objects.filter(
			shop=shop,
			product_variant__isnull=False,
			product_variant__shop=shop,
			product_variant__product__shop=shop,
			return_record__shop=shop,
			return_record__created_at__gte=demand_start,
			return_record__created_at__lt=demand_end,
			return_record__deleted_at__isnull=True,
			restocked=True,
			deleted_at__isnull=True,
		).values("product_variant_id").annotate(
			total_quantity_milli_units=Sum("quantity_milli_units"),
			recent_quantity_milli_units=Sum(
				"quantity_milli_units",
				filter=Q(return_record__created_at__gte=recent_start),
			),
			previous_quantity_milli_units=Sum(
				"quantity_milli_units",
				filter=Q(return_record__created_at__lt=recent_start),
			),
		)
		returned_by_variant = {
			row["product_variant_id"]: {
				"total": row["total_quantity_milli_units"] or 0,
				"recent": row["recent_quantity_milli_units"] or 0,
				"previous": row["previous_quantity_milli_units"] or 0,
			}
			for row in restocked_returns
		}
		inventory_rows = list(
			VariantInventory.objects.filter(
				shop=shop,
				deleted_at__isnull=True,
				product_variant__shop=shop,
				product_variant__is_active=True,
				product_variant__deleted_at__isnull=True,
				product_variant__product__shop=shop,
				product_variant__product__is_active=True,
				product_variant__product__deleted_at__isnull=True,
			).select_related("product_variant__product")
		)
		recommendations = []
		for inventory in inventory_rows:
			variant = inventory.product_variant
			on_hand = inventory.quantity_milli_units
			reorder_level = inventory.reorder_level_milli_units
			sold = sold_by_variant.get(variant.pk, {})
			returned = returned_by_variant.get(variant.pk, {})
			net_sold = max(0, sold.get("total", 0) - returned.get("total", 0))
			recent_net_sold = max(
				0,
				sold.get("recent", 0) - returned.get("recent", 0),
			)
			previous_net_sold = max(
				0,
				sold.get("previous", 0) - returned.get("previous", 0),
			)
			days_cover = round(on_hand * lookback_days / net_sold, 1) if net_sold else None
			below_reorder = reorder_level > 0 and on_hand <= reorder_level
			low_cover = days_cover is not None and days_cover <= 14
			if not below_reorder and not low_cover:
				continue
			forecast_14_day_demand = (
				recent_net_sold * 2 + previous_net_sold + 2
			) // 3
			target_quantity = max(reorder_level, forecast_14_day_demand)
			suggested_quantity = max(0, target_quantity - on_hand)
			piece_units = {"PIECE", "PIECES", "PC", "PCS", "EACH"}
			if variant.selling_unit.upper() in piece_units:
				suggested_quantity = (
					(suggested_quantity + 999) // 1000
				) * 1000
			history_days = min(
				lookback_days,
				max(
					1,
					(today - timezone.localtime(variant.created_at).date()).days + 1,
				),
			)
			if recent_net_sold > previous_net_sold * 1.2:
				sales_trend = "rising"
			elif recent_net_sold < previous_net_sold * 0.8:
				sales_trend = "falling"
			else:
				sales_trend = "steady"
			recommendations.append({
				"product_variant_id": str(variant.client_id),
				"name": variant.product.name,
				"image_url": variant.product.image_url,
				"variant": ShopSummaryReportView._variant_label(variant),
				"selling_unit": variant.selling_unit,
				"quantity_milli_units": on_hand,
				"reorder_level_milli_units": reorder_level,
				"average_daily_quantity_milli_units": round(net_sold / lookback_days),
				"days_of_cover": days_cover,
				"suggested_quantity_milli_units": suggested_quantity,
				"sales_trend": sales_trend,
				"history_days": history_days,
				"limited_sales_history": history_days < lookback_days,
				"reason": "out_of_stock" if on_hand == 0 else (
					"below_reorder" if below_reorder else "low_cover"
				),
			})
		recommendations.sort(
			key=lambda row: (
				row["days_of_cover"] is None,
				row["days_of_cover"] if row["days_of_cover"] is not None else float("inf"),
				row["quantity_milli_units"],
			)
		)

		slow_start = timezone.make_aware(
			datetime.combine(today - timedelta(days=59), time.min)
		)
		slow_end = timezone.make_aware(
			datetime.combine(today + timedelta(days=1), time.min)
		)
		sold_in_period = set(
			SaleItem.objects.filter(
				shop=shop,
				product_variant__isnull=False,
				product_variant__shop=shop,
				product_variant__product__shop=shop,
				deleted_at__isnull=True,
				sale__shop=shop,
				sale__created_at__gte=slow_start,
				sale__created_at__lt=slow_end,
				sale__deleted_at__isnull=True,
				sale__status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
			).values_list("product_variant_id", flat=True).distinct()
		)
		last_sales = {
			row["product_variant_id"]: row["last_sold"]
			for row in SaleItem.objects.filter(
				shop=shop,
				product_variant__isnull=False,
				product_variant__shop=shop,
				product_variant__product__shop=shop,
				deleted_at__isnull=True,
				sale__shop=shop,
				sale__created_at__lt=slow_end,
				sale__deleted_at__isnull=True,
				sale__status__in=[Sale.Status.COMPLETED, Sale.Status.REFUNDED],
			).values("product_variant_id").annotate(last_sold=Max("sale__created_at"))
		}
		slow_movers = []
		for inventory in inventory_rows:
			variant = inventory.product_variant
			if (
				inventory.quantity_milli_units <= 0
				or variant.pk in sold_in_period
				or timezone.localtime(variant.created_at).date()
				> today - timedelta(days=59)
			):
				continue
			last_sold = last_sales.get(variant.pk)
			slow_movers.append({
				"product_variant_id": str(variant.client_id),
				"name": variant.product.name,
				"variant": ShopSummaryReportView._variant_label(variant),
				"selling_unit": variant.selling_unit,
				"quantity_milli_units": inventory.quantity_milli_units,
				"last_sold_date": timezone.localtime(last_sold).date().isoformat()
				if last_sold else None,
			})
		slow_movers.sort(
			key=lambda row: row["last_sold_date"] is not None
		)
		return recommendations[:8], slow_movers[:5]

	@staticmethod
	def _variant_label(variant):
		if variant.subtype:
			return variant.subtype
		if variant.size_milli_units is not None:
			size = variant.size_milli_units / 1000
			size_label = str(int(size)) if size.is_integer() else str(size)
			return f"{size_label} {variant.size_unit or variant.selling_unit}"
		return variant.sku or variant.selling_unit

	@staticmethod
	def _date(value, default):
		if value is None:
			return default
		try:
			return datetime.strptime(value, "%Y-%m-%d").date()
		except ValueError as error:
			raise ValidationError({"date": "Use YYYY-MM-DD for report dates."}) from error
