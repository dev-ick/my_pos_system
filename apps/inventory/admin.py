from django.contrib import admin

from .models import Inventory, InventoryTransaction


@admin.register(Inventory)
class InventoryAdmin(admin.ModelAdmin):
    list_display = (
        "product",
        "quantity",
        "updated_at",
    )

    search_fields = (
        "product__name",
        "product__barcode",
        "product__sku",
    )

    list_filter = (
        "product__shop",
    )


@admin.register(InventoryTransaction)
class InventoryTransactionAdmin(admin.ModelAdmin):
    list_display = (
        "inventory",
        "transaction_type",
        "quantity",
        "quantity_before",
        "quantity_after",
        "created_by",
        "created_at",
    )

    search_fields = (
        "inventory__product__name",
        "inventory__product__barcode",
        "reference",
    )

    list_filter = (
        "transaction_type",
        "created_at",
        "inventory__product__shop",
    )

    readonly_fields = (
        "quantity_before",
        "quantity_after",
        "created_at",
    )