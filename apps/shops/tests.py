from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from .models import Shop

User = get_user_model()


class CurrentShopApiTests(APITestCase):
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

	def test_get_returns_only_authenticated_users_shop(self):
		result = self.client.get("/api/shops/me/")

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.assertEqual(result.data["id"], str(self.shop.client_id))
		self.assertEqual(result.data["name"], self.shop.name)
		self.assertNotEqual(result.data["id"], str(self.other_shop.client_id))
		self.assertEqual(result.data["motto"], "")

	def test_patch_updates_only_authenticated_users_shop(self):
		result = self.client.patch(
			"/api/shops/me/",
			{
				"name": "Shop A Updated",
				"motto": "Your satisfaction, our focus",
				"address": "Main Street",
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.shop.refresh_from_db()
		self.other_shop.refresh_from_db()
		self.assertEqual(self.shop.name, "Shop A Updated")
		self.assertEqual(self.shop.motto, "Your satisfaction, our focus")
		self.assertEqual(self.shop.address, "Main Street")
		self.assertEqual(self.other_shop.name, "Shop B")

	def test_shop_id_cannot_be_changed_by_client(self):
		result = self.client.patch(
			"/api/shops/me/",
			{"id": str(self.other_shop.client_id), "name": "Hijacked"},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_200_OK)
		self.shop.refresh_from_db()
		self.assertEqual(self.shop.client_id, self.user.shop.client_id)
		self.assertEqual(self.shop.name, "Hijacked")

	def test_current_shop_requires_authentication(self):
		self.client.force_authenticate(user=None)

		result = self.client.get("/api/shops/me/")

		self.assertEqual(result.status_code, status.HTTP_401_UNAUTHORIZED)
