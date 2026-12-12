from django.contrib import admin

from .models import Shop


@admin.register(Shop)
class ShopAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "motto",
        "phone",
        "mpesa_till_number",
        "is_active",
        "created_at",
    )

    search_fields = (
        "name",
        "motto",
        "phone",
        "mpesa_till_number",
    )

    list_filter = (
        "is_active",
    )