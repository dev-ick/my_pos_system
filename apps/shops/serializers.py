from rest_framework import serializers

from .models import Shop


class CurrentShopSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)

    class Meta:
        model = Shop
        fields = [
            "id",
            "name",
            "motto",
            "phone",
            "email",
            "address",
            "mpesa_till_number",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["is_active", "created_at", "updated_at"]