from datetime import datetime, timezone
import uuid

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shops.models import Shop
from apps.staff.models import StaffProfile

from .models import CashMovement, CashSession

User = get_user_model()


class CashSyncTests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop A")
        user = User.objects.create_user(
            username="owner@example.test",
            email="owner@example.test",
            password="Strong-test-password-123",
            role=User.Role.OWNER,
            shop=self.shop,
        )
        self.client.force_authenticate(user)
        self.staff = StaffProfile.objects.create(
            shop=self.shop,
            client_id=uuid.uuid4(),
            name="Cashier",
            role=StaffProfile.Role.CASHIER,
            created_at=datetime(2026, 10, 1, 8, tzinfo=timezone.utc),
            updated_at=datetime(2026, 10, 1, 8, tzinfo=timezone.utc),
        )
        self.opened_at = datetime(2026, 10, 1, 8, tzinfo=timezone.utc)

    def _session(self, session_id, device_id, **overrides):
        return {
            "id": str(session_id),
            "device_id": str(device_id),
            "staff_id": str(self.staff.client_id),
            "opening_float_cents": 10000,
            "status": "open",
            "opened_at": self.opened_at.isoformat(),
            "created_at": self.opened_at.isoformat(),
            "updated_at": self.opened_at.isoformat(),
            **overrides,
        }

    def test_closed_session_reconciles_idempotently(self):
        session_id = uuid.uuid4()
        device_id = uuid.uuid4()
        movement_id = uuid.uuid4()
        closed_at = datetime(2026, 10, 1, 17, tzinfo=timezone.utc)
        payload = {
            "sessions": [
                self._session(
                    session_id,
                    device_id,
                    status="closed",
                    closed_by_staff_id=str(self.staff.client_id),
                    counted_cash_cents=12000,
                    expected_cash_cents=12000,
                    variance_cents=0,
                    closed_at=closed_at.isoformat(),
                    updated_at=closed_at.isoformat(),
                )
            ],
            "movements": [
                {
                    "id": str(movement_id),
                    "cash_session_id": str(session_id),
                    "staff_id": str(self.staff.client_id),
                    "payment_id": None,
                    "sales_return_id": None,
                    "movement_type": "OWNER_CASH_IN",
                    "amount_cents": 2000,
                    "tendered_cents": None,
                    "change_cents": None,
                    "note": "Owner replenished the counter",
                    "created_at": datetime(2026, 10, 1, 12, tzinfo=timezone.utc).isoformat(),
                    "updated_at": datetime(2026, 10, 1, 12, tzinfo=timezone.utc).isoformat(),
                }
            ],
        }

        first = self.client.post("/api/cash/sync/", payload, format="json")
        second = self.client.post("/api/cash/sync/", payload, format="json")

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(first.data["sessions"][0]["expected_cash_cents"], 12000)
        self.assertEqual(
            CashSession.objects.filter(shop=self.shop).count(),
            1,
        )
        self.assertEqual(CashMovement.objects.filter(shop=self.shop).count(), 1)
        self.assertEqual(second.data["synced"], {"sessions": 0, "movements": 0})

    def test_multiple_devices_can_have_independent_open_sessions(self):
        payload = {
            "sessions": [
                self._session(uuid.uuid4(), uuid.uuid4()),
                self._session(uuid.uuid4(), uuid.uuid4()),
            ],
            "movements": [],
        }

        result = self.client.post("/api/cash/sync/", payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_200_OK)
        self.assertEqual(CashSession.objects.filter(shop=self.shop).count(), 2)
        self.assertEqual(
            len({row["device_id"] for row in result.data["sessions"]}),
            2,
        )

    def test_server_rejects_a_closed_balance_not_supported_by_movements(self):
        session_id = uuid.uuid4()
        closed_at = datetime(2026, 10, 1, 17, tzinfo=timezone.utc)
        payload = {
            "sessions": [
                self._session(
                    session_id,
                    uuid.uuid4(),
                    status="closed",
                    closed_by_staff_id=str(self.staff.client_id),
                    counted_cash_cents=11000,
                    expected_cash_cents=11000,
                    variance_cents=0,
                    closed_at=closed_at.isoformat(),
                    updated_at=closed_at.isoformat(),
                )
            ],
            "movements": [],
        }

        result = self.client.post("/api/cash/sync/", payload, format="json")

        self.assertEqual(result.status_code, status.HTTP_409_CONFLICT)
        self.assertFalse(CashSession.objects.filter(shop=self.shop).exists())
