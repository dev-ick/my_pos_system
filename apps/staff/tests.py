from datetime import datetime, timezone
import base64
import hashlib
import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shops.models import Shop

from .models import StaffPinCredential, StaffPinResetRequest, StaffProfile

User = get_user_model()


class StaffSyncTests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop A")
        self.other_shop = Shop.objects.create(name="Shop B")
        self.user = User.objects.create_user(
            username="owner@example.test",
            email="owner@example.test",
            password="A-Strong-Passphrase-8391",
            role=User.Role.OWNER,
            shop=self.shop,
        )
        self.client.force_authenticate(self.user)
        self.staff_id = uuid.uuid4()
        self.created_at = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)
        self.payload = {
            "staff": [
                {
                    "id": str(self.staff_id),
                    "name": "Cashier",
                    "phone": "+254700000002",
                    "email": "cashier@example.test",
                    "role": "CASHIER",
                    "is_active": True,
                    "created_at": self.created_at.isoformat(),
                    "updated_at": self.created_at.isoformat(),
                }
            ]
        }

    def test_sync_preserves_local_id_and_shop_scope(self):
        result = self.client.post("/api/staff/sync/", self.payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        record = StaffProfile.objects.get(shop=self.shop, client_id=self.staff_id)
        self.assertEqual(record.role, StaffProfile.Role.CASHIER)
        self.assertEqual(record.created_at, self.created_at)
        self.assertEqual(result.data["staff"][0]["id"], str(self.staff_id))

    def test_staff_sync_is_idempotent(self):
        first = self.client.post("/api/staff/sync/", self.payload, format="json")
        second = self.client.post("/api/staff/sync/", self.payload, format="json")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(StaffProfile.objects.filter(shop=self.shop).count(), 1)

    def test_staff_download_does_not_return_another_shops_records(self):
        StaffProfile.objects.create(
            shop=self.other_shop,
            client_id=uuid.uuid4(),
            name="Other Cashier",
            role=StaffProfile.Role.CASHIER,
            created_at=self.created_at,
            updated_at=self.created_at,
        )

        result = self.client.get("/api/staff/sync/")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(result.data["staff"], [])

    def test_staff_sync_requires_authentication(self):
        self.client.force_authenticate(user=None)

        result = self.client.get("/api/staff/sync/")

        self.assertEqual(result.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_cashier_can_sync_only_their_own_staff_profile(self):
        cashier = User.objects.create_user(
            username="cashier@example.test",
            email="cashier@example.test",
            password="test-password",
            role=User.Role.CASHIER,
            shop=self.shop,
        )
        self.client.force_authenticate(cashier)
        payload = {
            "staff": [{
                **self.payload["staff"][0],
                "email": cashier.email,
            }]
        }

        result = self.client.post("/api/staff/sync/", payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        profile = StaffProfile.objects.get(shop=self.shop, client_id=self.staff_id)
        self.assertEqual(profile.user, cashier)

    def test_cashier_cannot_sync_another_or_elevated_staff_profile(self):
        cashier = User.objects.create_user(
            username="cashier@example.test",
            email="cashier@example.test",
            password="test-password",
            role=User.Role.CASHIER,
            shop=self.shop,
        )
        other_profile_id = uuid.uuid4()
        StaffProfile.objects.create(
            shop=self.shop,
            client_id=other_profile_id,
            name="Other staff",
            role=StaffProfile.Role.CASHIER,
            created_at=self.created_at,
            updated_at=self.created_at,
        )
        self.client.force_authenticate(cashier)
        payload = {
            "staff": [{
                **self.payload["staff"][0],
                "id": str(other_profile_id),
                "email": cashier.email,
            }]
        }

        result = self.client.post("/api/staff/sync/", payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            StaffProfile.objects.get(shop=self.shop, client_id=other_profile_id).name,
            "Other staff",
        )

        payload["staff"][0]["id"] = str(uuid.uuid4())
        payload["staff"][0]["role"] = StaffProfile.Role.MANAGER
        elevated_result = self.client.post("/api/staff/sync/", payload, format="json")
        self.assertEqual(elevated_result.status_code, status.HTTP_403_FORBIDDEN)


class StaffPinManagementTests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop A")
        self.owner = User.objects.create_user(
            username="owner@example.test",
            email="owner@example.test",
            password="A-Strong-Passphrase-8391",
            role=User.Role.OWNER,
            shop=self.shop,
        )
        self.cashier = User.objects.create_user(
            username="cashier@example.test",
            email="cashier@example.test",
            password="A-Strong-Passphrase-8391",
            role=User.Role.CASHIER,
            shop=self.shop,
        )
        self.profile = StaffProfile.objects.create(
            shop=self.shop,
            client_id=uuid.uuid4(),
            user=self.cashier,
            name="Shop Cashier",
            email=self.cashier.email,
            role=StaffProfile.Role.CASHIER,
            created_at=datetime(2026, 9, 30, 12, tzinfo=timezone.utc),
            updated_at=datetime(2026, 9, 30, 12, tzinfo=timezone.utc),
        )

    def test_staff_can_request_reset_and_owner_can_set_new_central_pin(self):
        self.client.force_authenticate(self.cashier)
        requested = self.client.post("/api/staff/pin-reset-requests/", {}, format="json")
        self.assertEqual(requested.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            StaffPinResetRequest.objects.get(user=self.cashier).status,
            StaffPinResetRequest.Status.PENDING,
        )

        self.client.force_authenticate(self.owner)
        requests = self.client.get("/api/staff/pin-reset-requests/")
        self.assertEqual(requests.status_code, status.HTTP_200_OK)
        self.assertEqual(requests.data["requests"][0]["user_id"], self.cashier.pk)

        reset = self.client.post(
            f"/api/staff/accounts/{self.cashier.pk}/pin/",
            {"pin": "482913"},
            format="json",
        )
        self.assertEqual(reset.status_code, status.HTTP_200_OK)
        stored = StaffPinCredential.objects.get(user=self.cashier)
        salt = base64.urlsafe_b64decode(stored.salt + "==")
        verifier = base64.urlsafe_b64decode(stored.verifier + "=")
        expected = hashlib.pbkdf2_hmac(
            "sha256",
            b"482913",
            salt,
            stored.iterations,
        )
        self.assertEqual(verifier, expected)
        self.assertFalse(StaffPinResetRequest.objects.filter(
            user=self.cashier,
            status=StaffPinResetRequest.Status.PENDING,
        ).exists())

        self.client.force_authenticate(self.cashier)
        credential = self.client.get("/api/staff/pin/")
        self.assertEqual(credential.status_code, status.HTTP_200_OK)
        self.assertEqual(credential.data["credential"]["verifier"], stored.verifier)
        self.assertNotIn("482913", str(credential.data))

    def test_cashier_cannot_reset_another_staff_pin(self):
        self.client.force_authenticate(self.cashier)

        result = self.client.post(
            f"/api/staff/accounts/{self.cashier.pk}/pin/",
            {"pin": "482913"},
            format="json",
        )

        self.assertEqual(result.status_code, status.HTTP_403_FORBIDDEN)

    def test_pin_must_be_six_digits_and_staff_profile_must_be_active(self):
        self.client.force_authenticate(self.cashier)
        invalid = self.client.put(
            "/api/staff/pin/",
            {"pin": "1234"},
            format="json",
        )
        self.assertEqual(invalid.status_code, status.HTTP_400_BAD_REQUEST)

        self.profile.is_active = False
        self.profile.save(update_fields=["is_active"])
        rejected = self.client.put(
            "/api/staff/pin/",
            {"pin": "123456"},
            format="json",
        )
        self.assertEqual(rejected.status_code, status.HTTP_403_FORBIDDEN)