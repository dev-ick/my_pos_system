from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, permissions, response, status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.views import APIView

from apps.audit.services import record_event

from .serializers import (
	AccountRegistrationSerializer,
	EmailLoginSerializer,
	ShopAccountCreateSerializer,
	ShopAccountStatusSerializer,
	ShopAccountSerializer,
)

User = get_user_model()


def _account_payload(user):
	return {
		"id": user.pk,
		"email": user.email,
		"name": user.get_full_name() or user.email,
		"phone": user.phone,
		"role": user.role,
		"shop": {
			"id": str(user.shop.client_id),
			"name": user.shop.name,
		},
	}


def _token_payload(user):
	from rest_framework_simplejwt.tokens import RefreshToken

	refresh = RefreshToken.for_user(user)
	refresh["session_version"] = user.session_version
	return {
		"refresh": str(refresh),
		"access": str(refresh.access_token),
		"user": _account_payload(user),
	}


class RegisterOwnerView(generics.GenericAPIView):
	authentication_classes = []
	permission_classes = [permissions.AllowAny]
	serializer_class = AccountRegistrationSerializer

	def post(self, request, *args, **kwargs):
		serializer = self.get_serializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		user = serializer.save()
		record_event(
			shop=user.shop,
			actor=user,
			event_type="account.owner_registered",
			entity_type="account",
			metadata={"role": user.role},
		)
		return response.Response(
			_token_payload(user),
			status=status.HTTP_201_CREATED,
		)


class EmailLoginView(generics.GenericAPIView):
	authentication_classes = []
	permission_classes = [permissions.AllowAny]
	serializer_class = EmailLoginSerializer

	def post(self, request, *args, **kwargs):
		serializer = self.get_serializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		return response.Response(_token_payload(serializer.validated_data["user"]))


class CurrentAccountView(APIView):
	def get(self, request):
		return response.Response(_account_payload(request.user))


class ShopAccountsView(APIView):
	permission_classes = [permissions.IsAuthenticated]

	def get(self, request):
		self._owner_shop(request)
		accounts = request.user.shop.users.all().order_by(
			"first_name",
			"email",
		)
		return response.Response(
			{"accounts": ShopAccountSerializer(accounts, many=True).data}
		)

	def post(self, request):
		shop = self._owner_shop(request)
		serializer = ShopAccountCreateSerializer(
			data=request.data,
			context={"request": request},
		)
		serializer.is_valid(raise_exception=True)
		account = serializer.save()
		record_event(
			shop=shop,
			actor=request.user,
			event_type="account.shop_user_created",
			entity_type="account",
			metadata={"role": account.role},
		)
		return response.Response(
			ShopAccountSerializer(account).data,
			status=status.HTTP_201_CREATED,
		)

	@staticmethod
	def _owner_shop(request):
		shop = request.user.shop
		if shop is None or not shop.is_active:
			raise NotFound("No active shop is attached to this account.")
		if request.user.role != User.Role.OWNER:
			raise PermissionDenied("Only the shop owner can manage accounts.")
		return shop


class ShopAccountDetailView(APIView):
	permission_classes = [permissions.IsAuthenticated]

	def patch(self, request, account_id):
		shop = ShopAccountsView._owner_shop(request)
		account = self._get_managed_account(shop, account_id)
		serializer = ShopAccountStatusSerializer(
			data=request.data,
			partial=True,
		)
		serializer.is_valid(raise_exception=True)
		changes = serializer.validated_data
		update_fields = []
		if "name" in changes:
			account.first_name = changes["name"]
			account.last_name = ""
			update_fields.extend(["first_name", "last_name"])
		if "phone" in changes:
			account.phone = changes["phone"]
			update_fields.append("phone")
		if "role" in changes:
			account.role = changes["role"]
			update_fields.append("role")
		if "is_active" in changes:
			account.is_active = changes["is_active"]
			update_fields.append("is_active")
		if changes.get("is_active") is False:
			account.session_version += 1
			update_fields.append("session_version")
		if update_fields:
			account.save(update_fields=update_fields)
		from apps.staff.models import StaffProfile

		profile = StaffProfile.objects.filter(shop=shop, user=account).first()
		if profile is not None:
			profile_fields = []
			if "name" in changes:
				profile.name = changes["name"]
				profile_fields.append("name")
			if "phone" in changes:
				profile.phone = changes["phone"] or None
				profile_fields.append("phone")
			if "role" in changes:
				profile.role = changes["role"]
				profile_fields.append("role")
			if profile_fields:
				profile.updated_at = timezone.now()
				profile_fields.append("updated_at")
				profile.save(update_fields=profile_fields)
		event = (
			"account.shop_user_reactivated"
			if changes.get("is_active") is True
			else "account.shop_user_deactivated"
			if changes.get("is_active") is False
			else "account.shop_user_updated"
		)
		record_event(
			shop=shop,
			actor=request.user,
			event_type=event,
			entity_type="account",
			metadata={
				"account_id": account.pk,
				"role": account.role,
				"changed_fields": sorted(changes),
			},
		)
		return response.Response(ShopAccountSerializer(account).data)

	def post(self, request, account_id):
		shop = ShopAccountsView._owner_shop(request)
		account = self._get_managed_account(shop, account_id)
		account.session_version += 1
		account.save(update_fields=["session_version"])
		record_event(
			shop=shop,
			actor=request.user,
			event_type="account.sessions_revoked",
			entity_type="account",
			metadata={"account_id": account.pk},
		)
		return response.Response({"revoked": True})

	def delete(self, request, account_id):
		shop = ShopAccountsView._owner_shop(request)
		account = self._get_managed_account(shop, account_id)
		metadata = {
			"account_id": account.pk,
			"email": account.email,
			"role": account.role,
		}
		record_event(
			shop=shop,
			actor=request.user,
			event_type="account.shop_user_deleted",
			entity_type="account",
			metadata=metadata,
		)
		account.delete()
		return response.Response(status=status.HTTP_204_NO_CONTENT)

	@staticmethod
	def _get_managed_account(shop, account_id):
		account = get_object_or_404(User, pk=account_id, shop=shop)
		if account.role == User.Role.OWNER:
			raise PermissionDenied("The shop owner account cannot be changed here.")
		return account
