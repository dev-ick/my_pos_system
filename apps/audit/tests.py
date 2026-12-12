from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shops.models import Shop

from .models import AuditEvent
from .services import record_event

User = get_user_model()


class AuditEventTests(APITestCase):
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

	def test_record_event_is_visible_only_to_its_shop(self):
		record_event(
			shop=self.shop,
			actor=self.user,
			event_type="catalog.synced",
			entity_type="catalog",
			metadata={"products": 2},
		)
		record_event(
			shop=self.other_shop,
			event_type="payment.c2b.confirmed",
			entity_type="payment",
		)

		result = self.client.get("/api/audit/events/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(len(result.data["events"]), 1)
		self.assertEqual(result.data["events"][0]["metadata"], {"products": 2})

	def test_actor_cannot_be_written_to_another_shops_audit(self):
		with self.assertRaises(ValueError):
			record_event(
				shop=self.other_shop,
				actor=self.user,
				event_type="unsafe.event",
				entity_type="shop",
			)
		self.assertEqual(AuditEvent.objects.count(), 0)

	def test_audit_events_can_be_filtered_to_a_staff_account(self):
		other_actor = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.CASHIER,
			shop=self.shop,
		)
		record_event(
			shop=self.shop,
			actor=self.user,
			event_type="sale.synced",
			entity_type="sale",
		)
		record_event(
			shop=self.shop,
			actor=other_actor,
			event_type="inventory.synced",
			entity_type="inventory",
		)

		result = self.client.get(
			"/api/audit/events/?actor_email=cashier%40example.test"
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(len(result.data["events"]), 1)
		self.assertEqual(result.data["events"][0]["event_type"], "inventory.synced")
		self.assertEqual(
			result.data["events"][0]["actor_email"],
			"cashier@example.test",
		)

	def test_audit_events_require_authentication(self):
		self.client.force_authenticate(user=None)

		result = self.client.get("/api/audit/events/")

		self.assertEqual(result.status_code, status.HTTP_401_UNAUTHORIZED)

# Create your tests here.
