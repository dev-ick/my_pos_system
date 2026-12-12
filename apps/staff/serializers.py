from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.accounts.sync import versioned_update_or_create
from .models import StaffProfile

User = get_user_model()


class StaffProfileInputSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField(max_length=150)
    phone = serializers.CharField(required=False, allow_null=True, allow_blank=True, max_length=20)
    email = serializers.EmailField(required=False, allow_null=True, allow_blank=True)
    role = serializers.ChoiceField(choices=StaffProfile.Role.choices)
    is_active = serializers.BooleanField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()
    deleted_at = serializers.DateTimeField(required=False, allow_null=True)


class StaffSyncSerializer(serializers.Serializer):
    staff = StaffProfileInputSerializer(many=True, required=False)

    def validate(self, attrs):
        request = self.context.get("request")
        if request is None or request.user.role != User.Role.CASHIER:
            return attrs

        items = attrs.get("staff", [])
        user = request.user
        if len(items) != 1:
            raise PermissionDenied("Cashiers can sync only their own staff profile.")

        item = items[0]
        profile = StaffProfile.objects.filter(shop=self.context["shop"], user=user).first()
        profile_for_id = StaffProfile.objects.filter(
            shop=self.context["shop"],
            client_id=item["id"],
        ).first()
        if (
            (item.get("email") or "").strip().lower() != user.email.strip().lower()
            or item["role"] != StaffProfile.Role.CASHIER
            or not item["is_active"]
            or item.get("deleted_at") is not None
            or (profile is not None and item["id"] != profile.client_id)
            or (
                profile_for_id is not None
                and profile_for_id.user_id != user.pk
                and (profile_for_id.email or "").strip().lower()
                != user.email.strip().lower()
            )
        ):
            raise PermissionDenied("Cashiers can sync only their own staff profile.")
        return attrs

    def create(self, validated_data):
        shop = self.context["shop"]
        items = validated_data.get("staff", [])
        try:
            with transaction.atomic():
                for item in items:
                    values = dict(item)
                    client_id = values.pop("id")
                    email = values.get("email")
                    values["user"] = (
                        User.objects.filter(shop=shop, email__iexact=email).first()
                        if email
                        else None
                    )
                    versioned_update_or_create(
                        StaffProfile,
                        shop=shop,
                        client_id=client_id,
                        defaults=values,
                        updated_at=values.get("updated_at"),
                    )
        except IntegrityError as error:
            raise serializers.ValidationError(
                "Staff sync conflicts with an existing account or profile in this shop."
            ) from error
        return {"staff": len(items)}


class StaffProfileOutputSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="client_id", read_only=True)

    class Meta:
        model = StaffProfile
        fields = [
            "id",
            "name",
            "phone",
            "email",
            "role",
            "is_active",
            "created_at",
            "updated_at",
            "deleted_at",
        ]