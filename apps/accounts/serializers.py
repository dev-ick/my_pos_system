from django.contrib.auth import authenticate, get_user_model, password_validation
from django.db import IntegrityError, transaction
from rest_framework import serializers

from apps.shops.models import Shop

User = get_user_model()


class AccountRegistrationSerializer(serializers.Serializer):
    shop_id = serializers.UUIDField()
    shop_name = serializers.CharField(max_length=150)
    shop_motto = serializers.CharField(
        max_length=160,
        required=False,
        allow_blank=True,
    )
    shop_phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    mpesa_till_number = serializers.CharField(
        max_length=20,
        required=False,
        allow_blank=True,
    )
    owner_name = serializers.CharField(max_length=150)
    owner_phone = serializers.CharField(max_length=20, required=False, allow_blank=True)
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8, trim_whitespace=False)

    def validate_email(self, value):
        return value.lower()

    def validate(self, attrs):
        email = attrs["email"]
        shop = Shop.objects.filter(client_id=attrs["shop_id"]).first()
        if shop is not None:
            existing_user = User.objects.filter(email=email, shop=shop).first()
            if existing_user and existing_user.check_password(attrs["password"]):
                attrs["existing_user"] = existing_user
                return attrs
            raise serializers.ValidationError(
                {"shop_id": "This shop is already registered to a different account."}
            )
        if User.objects.filter(email=email).exists():
            raise serializers.ValidationError(
                {"email": "An account with this email already exists."}
            )
        password_validation.validate_password(attrs["password"])
        return attrs

    def create(self, validated_data):
        existing_user = validated_data.get("existing_user")
        if existing_user is not None:
            return existing_user

        try:
            with transaction.atomic():
                shop = Shop.objects.create(
                    client_id=validated_data["shop_id"],
                    name=validated_data["shop_name"],
                    motto=validated_data.get("shop_motto", ""),
                    phone=validated_data.get("shop_phone", ""),
                    mpesa_till_number=validated_data.get("mpesa_till_number", ""),
                )
                return User.objects.create_user(
                    username=validated_data["email"],
                    email=validated_data["email"],
                    password=validated_data["password"],
                    first_name=validated_data["owner_name"],
                    phone=validated_data.get("owner_phone", ""),
                    role=User.Role.OWNER,
                    shop=shop,
                )
        except IntegrityError as error:
            raise serializers.ValidationError(
                "This account or shop is already registered."
            ) from error


class EmailLoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        email = attrs["email"].lower()
        user_record = User.objects.filter(email=email).first()
        user = None
        if user_record is not None:
            user = authenticate(
                request=self.context.get("request"),
                username=user_record.username,
                password=attrs["password"],
            )
        if (
            user is None
            or not user.is_active
            or user.shop_id is None
            or not user.shop.is_active
        ):
            raise serializers.ValidationError("Invalid email or password.")
        attrs["user"] = user
        return attrs


class ShopAccountSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="get_full_name", read_only=True)

    class Meta:
        model = User
        fields = ["id", "name", "email", "phone", "role", "is_active"]
        read_only_fields = fields


class ShopAccountCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    password = serializers.CharField(
        write_only=True,
        min_length=8,
        trim_whitespace=False,
    )
    role = serializers.ChoiceField(
        choices=[User.Role.MANAGER, User.Role.CASHIER],
    )

    def validate_email(self, value):
        value = value.lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                "An account with this email already exists."
            )
        return value

    def validate_password(self, value):
        password_validation.validate_password(value)
        return value

    def create(self, validated_data):
        shop = self.context["request"].user.shop
        email = validated_data["email"]
        return User.objects.create_user(
            username=email,
            email=email,
            password=validated_data["password"],
            first_name=validated_data["name"],
            role=validated_data["role"],
            shop=shop,
        )


class ShopAccountStatusSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150, required=False)
    phone = serializers.CharField(max_length=20, allow_blank=True, required=False)
    role = serializers.ChoiceField(
        choices=[User.Role.MANAGER, User.Role.CASHIER],
        required=False,
    )
    is_active = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Provide at least one account change.")
        return attrs