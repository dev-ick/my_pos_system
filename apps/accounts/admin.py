from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = (
        "username",
        "email",
        "shop",
        "role",
        "is_active",
    )

    list_filter = (
        "role",
        "shop",
        "is_active",
    )

    search_fields = (
        "username",
        "email",
    )

    fieldsets = UserAdmin.fieldsets + (
        (
            "POS Information",
            {
                "fields": (
                    "shop",
                    "role",
                ),
            },
        ),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        (
            "POS Information",
            {
                "fields": (
                    "shop",
                    "role",
                ),
            },
        ),
    )