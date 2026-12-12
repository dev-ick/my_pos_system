import base64
import hashlib
import re
import secrets

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import permissions, response, status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.views import APIView

from apps.audit.services import record_event
from apps.accounts.permissions import (
    OWNER_MANAGER_ROLES,
    SHOP_ROLES,
    ShopRolePermission,
)

from .models import StaffPinCredential, StaffPinResetRequest, StaffProfile
from .serializers import StaffProfileOutputSerializer, StaffSyncSerializer

User = get_user_model()
PIN_ITERATIONS = 120000


class StaffSyncView(APIView):
    permission_classes = [ShopRolePermission]
    role_permissions = {
        "GET": SHOP_ROLES,
        "POST": SHOP_ROLES,
    }

    def get(self, request):
        shop = self._shop(request)
        records = StaffProfile.objects.filter(shop=shop)
        return response.Response(
            {"staff": StaffProfileOutputSerializer(records, many=True).data}
        )

    def post(self, request):
        shop = self._shop(request)
        serializer = StaffSyncSerializer(
            data=request.data,
            context={"shop": shop, "request": request},
        )
        serializer.is_valid(raise_exception=True)
        result = serializer.save()
        record_event(
            shop=shop,
            actor=request.user,
            event_type="staff.synced",
            entity_type="staff",
            metadata=result,
        )
        records = StaffProfile.objects.filter(shop=shop)
        return response.Response(
            {
                "synced": result,
                "staff": StaffProfileOutputSerializer(records, many=True).data,
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _shop(request):
        shop = request.user.shop
        if shop is None or not shop.is_active:
            raise NotFound("No active shop is attached to this account.")
        return shop


class StaffPinView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        credential = StaffPinCredential.objects.filter(user=request.user).first()
        return response.Response(
            {
                "credential": (
                    {
                        "salt": credential.salt,
                        "verifier": credential.verifier,
                        "iterations": credential.iterations,
                    }
                    if credential is not None
                    else None
                )
            }
        )

    def put(self, request):
        pin = request.data.get("pin")
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{6}", pin):
            return response.Response(
                {"pin": ["PIN must contain exactly six digits."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        shop = request.user.shop
        if shop is None or not shop.is_active:
            raise NotFound("No active shop is attached to this account.")
        profile = StaffProfile.objects.filter(
            shop=shop,
            user=request.user,
        ).first()
        if profile is not None and (
            not profile.is_active or profile.deleted_at is not None
        ):
            raise PermissionDenied("This staff profile is inactive.")
        credential = _store_pin(request.user, pin)
        record_event(
            shop=shop,
            actor=request.user,
            event_type="staff.pin_set",
            entity_type="staff",
            metadata={"iterations": credential.iterations},
        )
        return self.get(request)


class StaffPinResetRequestsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        _require_owner(request.user)
        shop = _active_shop(request.user)
        requests = StaffPinResetRequest.objects.filter(
            shop=shop,
            status=StaffPinResetRequest.Status.PENDING,
        ).select_related("user")
        return response.Response(
            {
                "requests": [
                    {
                        "id": item.pk,
                        "user_id": item.user_id,
                        "name": item.user.get_full_name() or item.user.email,
                        "email": item.user.email,
                        "created_at": item.created_at,
                    }
                    for item in requests
                ]
            }
        )

    def post(self, request):
        shop = _active_shop(request.user)
        if request.user.role == User.Role.OWNER:
            raise PermissionDenied("The owner does not need to request a PIN reset.")
        profile = StaffProfile.objects.filter(
            shop=shop,
            user=request.user,
        ).first()
        if profile is not None and (
            not profile.is_active or profile.deleted_at is not None
        ):
            raise PermissionDenied("This staff profile is inactive.")
        item, _ = StaffPinResetRequest.objects.get_or_create(
            shop=shop,
            user=request.user,
            status=StaffPinResetRequest.Status.PENDING,
        )
        record_event(
            shop=shop,
            actor=request.user,
            event_type="staff.pin_reset_requested",
            entity_type="staff",
            metadata={"request_id": item.pk},
        )
        return response.Response(
            {"id": item.pk, "status": item.status},
            status=status.HTTP_201_CREATED,
        )


class StaffPinResetView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, account_id):
        _require_owner(request.user)
        shop = _active_shop(request.user)
        account = User.objects.filter(pk=account_id, shop=shop).first()
        if account is None or account.role == User.Role.OWNER:
            raise NotFound("Staff account was not found.")
        pin = request.data.get("pin")
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{6}", pin):
            return response.Response(
                {"pin": ["PIN must contain exactly six digits."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        credential = _store_pin(account, pin)
        requests = StaffPinResetRequest.objects.filter(
            shop=shop,
            user=account,
            status=StaffPinResetRequest.Status.PENDING,
        )
        request_ids = list(requests.values_list("pk", flat=True))
        requests.update(
            status=StaffPinResetRequest.Status.COMPLETED,
            completed_at=timezone.now(),
        )
        record_event(
            shop=shop,
            actor=request.user,
            event_type="staff.pin_reset",
            entity_type="staff",
            metadata={
                "account_id": account.pk,
                "completed_request_ids": request_ids,
                "iterations": credential.iterations,
            },
        )
        return response.Response({"reset": True})


def _store_pin(user, pin):
    salt = secrets.token_bytes(16)
    verifier = hashlib.pbkdf2_hmac(
        "sha256",
        pin.encode("utf-8"),
        salt,
        PIN_ITERATIONS,
    )
    return StaffPinCredential.objects.update_or_create(
        user=user,
        defaults={
            "salt": base64.urlsafe_b64encode(salt).decode("ascii").rstrip("="),
            "verifier": base64.urlsafe_b64encode(verifier).decode("ascii").rstrip("="),
            "iterations": PIN_ITERATIONS,
        },
    )[0]


def _active_shop(user):
    shop = user.shop
    if shop is None or not shop.is_active:
        raise NotFound("No active shop is attached to this account.")
    return shop


def _require_owner(user):
    if user.role != User.Role.OWNER:
        raise PermissionDenied("Only the shop owner can manage PIN resets.")