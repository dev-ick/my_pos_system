from django.contrib import admin

from .models import Product


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):

    list_display = (
        "name",
        "barcode",
        "sku",
        "shop",
        "unit",
        "cost_price",
        "selling_price",
        "reorder_level",
        "is_active",
    )

    list_filter = (
        "shop",
        "category",
        "unit",
        "is_active",
    )

    search_fields = (
        "name",
        "barcode",
        "sku",
    )

    ordering = (
        "name",
    )