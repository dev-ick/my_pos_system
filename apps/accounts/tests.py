import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from apps.shops.models import Shop
from apps.staff.models import StaffProfile

User = get_user_model()


class AccountApiTests(APITestCase):
	def setUp(self):
		self.shop_id = uuid.uuid4()
		self.registration = {
			"shop_id": str(self.shop_id),
			"shop_name": "Corner Shop",
			"shop_motto": "Your satisfaction, our focus",
			"shop_phone": "+254700000001",
			"mpesa_till_number": "123456",
			"owner_name": "Shop Owner",
			"owner_phone": "+254700000001",
			"email": "owner@example.test",
			"password": "A-Strong-Passphrase-8391",
		}

	def test_register_owner_binds_cloud_account_to_local_shop_id(self):
		result = self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_201_CREATED)
		self.assertTrue(result.data["access"])
		self.assertEqual(result.data["user"]["shop"]["id"], str(self.shop_id))
		user = User.objects.get(email="owner@example.test")
		self.assertEqual(user.shop.client_id, self.shop_id)
		self.assertEqual(user.shop.motto, "Your satisfaction, our focus")
		self.assertTrue(user.check_password(self.registration["password"]))

	def test_registration_retry_for_same_shop_and_credentials_is_idempotent(self):
		first = self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		second = self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)

		self.assertEqual(first.status_code, status.HTTP_201_CREATED)
		self.assertEqual(second.status_code, status.HTTP_201_CREATED)
		self.assertEqual(Shop.objects.count(), 1)
		self.assertEqual(User.objects.count(), 1)

	def test_refresh_token_lifetime_is_seven_days(self):
		result = self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		refresh = RefreshToken(result.data["refresh"])

		self.assertEqual(
			timedelta(seconds=refresh["exp"] - refresh["iat"]),
			timedelta(days=7),
		)

	def test_existing_account_cannot_claim_another_shop(self):
		self.client.post("/api/auth/register/", self.registration, format="json")
		other_registration = {**self.registration, "shop_id": str(uuid.uuid4())}

		result = self.client.post(
			"/api/auth/register/",
			other_registration,
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(Shop.objects.count(), 1)

	def test_login_and_current_account_use_the_authenticated_shop(self):
		self.client.post("/api/auth/register/", self.registration, format="json")
		login = self.client.post(
			"/api/auth/login/",
			{
				"email": self.registration["email"],
				"password": self.registration["password"],
			},
			format="json",
		)
		self.assertEqual(login.status_code, status.HTTP_200_OK)
		self.client.credentials(
			HTTP_AUTHORIZATION=f"Bearer {login.data['access']}"
		)

		current = self.client.get("/api/auth/me/")

		self.assertEqual(current.status_code, status.HTTP_200_OK)
		self.assertEqual(current.data["shop"]["id"], str(self.shop_id))

	def test_deactivated_user_cannot_login_use_access_token_or_refresh(self):
		registered = self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		user = User.objects.get(email=self.registration["email"])
		user.is_active = False
		user.save(update_fields=["is_active"])

		login = self.client.post(
			"/api/auth/login/",
			{
				"email": self.registration["email"],
				"password": self.registration["password"],
			},
			format="json",
		)
		self.client.credentials(
			HTTP_AUTHORIZATION=f"Bearer {registered.data['access']}"
		)
		current = self.client.get("/api/auth/me/")
		refresh = self.client.post(
			"/api/auth/refresh/",
			{"refresh": registered.data["refresh"]},
			format="json",
		)

		self.assertEqual(login.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(current.status_code, status.HTTP_401_UNAUTHORIZED)
		self.assertEqual(refresh.status_code, status.HTTP_401_UNAUTHORIZED)

	def test_inactive_shop_cannot_be_accessed_or_refreshed(self):
		registered = self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		shop = Shop.objects.get(client_id=self.shop_id)
		shop.is_active = False
		shop.save(update_fields=["is_active"])

		self.client.credentials(
			HTTP_AUTHORIZATION=f"Bearer {registered.data['access']}"
		)
		current = self.client.get("/api/auth/me/")
		refresh = self.client.post(
			"/api/auth/refresh/",
			{"refresh": registered.data["refresh"]},
			format="json",
		)

		self.assertEqual(current.status_code, status.HTTP_401_UNAUTHORIZED)
		self.assertEqual(refresh.status_code, status.HTTP_401_UNAUTHORIZED)

	def test_cashier_and_manager_roles_are_enforced_by_api(self):
		self.client.post("/api/auth/register/", self.registration, format="json")
		owner = User.objects.get(email=self.registration["email"])
		manager = User.objects.create_user(
			username="manager@example.test",
			email="manager@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.MANAGER,
			shop=owner.shop,
		)
		cashier = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="A-Strong-Passphrase-8391",
			role=User.Role.CASHIER,
			shop=owner.shop,
		)

		self.client.force_authenticate(user=manager)
		self.assertEqual(
			self.client.post("/api/products/sync/", {}, format="json").status_code,
			status.HTTP_200_OK,
		)
		self.assertEqual(
			self.client.post("/api/purchases/sync/", {}, format="json").status_code,
			status.HTTP_200_OK,
		)
		self.assertEqual(
			self.client.get("/api/reports/summary/").status_code,
			status.HTTP_200_OK,
		)
		self.assertEqual(
			self.client.post(
				"/api/auth/accounts/",
				{
					"name": "Another cashier",
					"email": "another@example.test",
					"password": "A-Strong-Passphrase-8391",
					"role": User.Role.CASHIER,
				},
				format="json",
			).status_code,
			status.HTTP_403_FORBIDDEN,
		)

		self.client.force_authenticate(user=cashier)
		self.assertEqual(
			self.client.get("/api/products/sync/").status_code,
			status.HTTP_200_OK,
		)
		self.assertEqual(
			self.client.get("/api/purchases/sync/").status_code,
			status.HTTP_200_OK,
		)
		self.assertEqual(
			self.client.get("/api/reports/summary/").status_code,
			status.HTTP_403_FORBIDDEN,
		)
		self.assertEqual(
			self.client.post("/api/products/sync/", {}, format="json").status_code,
			status.HTTP_403_FORBIDDEN,
		)
		self.assertEqual(
			self.client.post("/api/purchases/sync/", {}, format="json").status_code,
			status.HTTP_403_FORBIDDEN,
		)

	def test_current_account_requires_authentication(self):
		result = self.client.get("/api/auth/me/")

		self.assertEqual(result.status_code, status.HTTP_401_UNAUTHORIZED)

	def test_owner_can_create_manager_and_cashier_accounts_for_their_shop(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		self.client.force_authenticate(
			user=User.objects.get(email=self.registration["email"])
		)

		for role in (User.Role.MANAGER, User.Role.CASHIER):
			result = self.client.post(
				"/api/auth/accounts/",
				{
					"name": f"Shop {role.title()}",
					"email": f"{role.lower()}@example.test",
					"password": "A-Strong-Passphrase-8391",
					"role": role,
				},
				format="json",
			)

			self.assertEqual(result.status_code, status.HTTP_201_CREATED)
			created_user = User.objects.get(email=f"{role.lower()}@example.test")
			self.assertEqual(created_user.shop.client_id, self.shop_id)
			self.assertEqual(created_user.role, role)
			self.assertEqual(result.data["role"], role)

	def test_non_owner_cannot_manage_shop_accounts(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		owner = User.objects.get(email=self.registration["email"])
		manager = User.objects.create_user(
			username="manager@example.test",
			email="manager@example.test",
			password="A-Strong-Passphrase-8391",
			first_name="Shop Manager",
			role=User.Role.MANAGER,
			shop=owner.shop,
		)
		self.client.force_authenticate(user=manager)

		result = self.client.post(
			"/api/auth/accounts/",
			{
				"name": "Unauthorized",
				"email": "unauthorized@example.test",
				"password": "A-Strong-Passphrase-8391",
				"role": User.Role.CASHIER,
			},
			format="json",
		)

		self.assertEqual(result.status_code, status.HTTP_403_FORBIDDEN)
		self.assertFalse(User.objects.filter(email="unauthorized@example.test").exists())
		self.assertEqual(
			self.client.get("/api/auth/accounts/").status_code,
			status.HTTP_403_FORBIDDEN,
		)

	def test_account_list_and_creation_are_confined_to_authenticated_shop(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		owner = User.objects.get(email=self.registration["email"])
		other_shop = Shop.objects.create(
			client_id=uuid.uuid4(),
			name="Other Shop",
		)
		User.objects.create_user(
			username="other@example.test",
			email="other@example.test",
			password="A-Strong-Passphrase-8391",
			first_name="Other User",
			role=User.Role.CASHIER,
			shop=other_shop,
		)
		self.client.force_authenticate(user=owner)

		list_result = self.client.get("/api/auth/accounts/")

		self.assertEqual(list_result.status_code, status.HTTP_200_OK)
		self.assertEqual(
			[item["email"] for item in list_result.data["accounts"]],
			[self.registration["email"]],
		)

		create_result = self.client.post(
			"/api/auth/accounts/",
			{
				"name": "New Cashier",
				"email": "new-cashier@example.test",
				"password": "A-Strong-Passphrase-8391",
				"role": User.Role.CASHIER,
				"shop_id": str(other_shop.client_id),
			},
			format="json",
		)

		self.assertEqual(create_result.status_code, status.HTTP_201_CREATED)
		self.assertEqual(
			User.objects.get(email="new-cashier@example.test").shop,
			owner.shop,
		)

	def test_owner_can_deactivate_and_reactivate_shop_accounts(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		owner = User.objects.get(email=self.registration["email"])
		account = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="A-Strong-Passphrase-8391",
			first_name="Shop Cashier",
			role=User.Role.CASHIER,
			shop=owner.shop,
		)
		self.client.force_authenticate(user=owner)

		deactivate = self.client.patch(
			f"/api/auth/accounts/{account.pk}/",
			{"is_active": False},
			format="json",
		)
		account.refresh_from_db()
		self.assertEqual(deactivate.status_code, status.HTTP_200_OK)
		self.assertFalse(account.is_active)
		list_result = self.client.get("/api/auth/accounts/")
		self.assertIn(
			account.pk,
			[item["id"] for item in list_result.data["accounts"]],
		)

		reactivate = self.client.patch(
			f"/api/auth/accounts/{account.pk}/",
			{"is_active": True},
			format="json",
		)
		account.refresh_from_db()
		self.assertEqual(reactivate.status_code, status.HTTP_200_OK)
		self.assertTrue(account.is_active)

	def test_owner_can_edit_staff_account_and_revoke_all_sessions(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		owner = User.objects.get(email=self.registration["email"])
		account = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="A-Strong-Passphrase-8391",
			first_name="Old Name",
			role=User.Role.CASHIER,
			shop=owner.shop,
		)
		profile = StaffProfile.objects.create(
			shop=owner.shop,
			client_id=uuid.uuid4(),
			user=account,
			name="Old Name",
			email=account.email,
			role="CASHIER",
			created_at=timezone.now(),
			updated_at=timezone.now(),
		)
		refresh = RefreshToken.for_user(account)
		self.client.force_authenticate(user=owner)

		updated = self.client.patch(
			f"/api/auth/accounts/{account.pk}/",
			{
				"name": "Updated Name",
				"phone": "+254700000003",
				"role": User.Role.MANAGER,
			},
			format="json",
		)

		account.refresh_from_db()
		profile.refresh_from_db()
		self.assertEqual(updated.status_code, status.HTTP_200_OK)
		self.assertEqual(account.get_full_name(), "Updated Name")
		self.assertEqual(account.phone, "+254700000003")
		self.assertEqual(account.role, User.Role.MANAGER)
		self.assertEqual(profile.name, "Updated Name")
		self.assertEqual(profile.phone, "+254700000003")
		self.assertEqual(profile.role, "MANAGER")

		revoked = self.client.post(f"/api/auth/accounts/{account.pk}/", {}, format="json")
		self.assertEqual(revoked.status_code, status.HTTP_200_OK)
		self.client.force_authenticate(user=None)
		self.client.credentials(
			HTTP_AUTHORIZATION=f"Bearer {str(refresh.access_token)}"
		)
		self.assertEqual(
			self.client.get("/api/auth/me/").status_code,
			status.HTTP_401_UNAUTHORIZED,
		)
		refreshed = self.client.post(
			"/api/auth/refresh/",
			{"refresh": str(refresh)},
			format="json",
		)
		self.assertEqual(refreshed.status_code, status.HTTP_401_UNAUTHORIZED)

	def test_owner_can_permanently_delete_a_shop_account(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		owner = User.objects.get(email=self.registration["email"])
		account = User.objects.create_user(
			username="cashier@example.test",
			email="cashier@example.test",
			password="A-Strong-Passphrase-8391",
			first_name="Shop Cashier",
			role=User.Role.CASHIER,
			shop=owner.shop,
		)
		self.client.force_authenticate(user=owner)

		result = self.client.delete(f"/api/auth/accounts/{account.pk}/")

		self.assertEqual(result.status_code, status.HTTP_204_NO_CONTENT)
		self.assertFalse(User.objects.filter(pk=account.pk).exists())

	def test_owner_account_cannot_be_deactivated_or_deleted(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		owner = User.objects.get(email=self.registration["email"])
		self.client.force_authenticate(user=owner)

		deactivate = self.client.patch(
			f"/api/auth/accounts/{owner.pk}/",
			{"is_active": False},
			format="json",
		)
		delete = self.client.delete(f"/api/auth/accounts/{owner.pk}/")

		self.assertEqual(deactivate.status_code, status.HTTP_403_FORBIDDEN)
		self.assertEqual(delete.status_code, status.HTTP_403_FORBIDDEN)
		owner.refresh_from_db()
		self.assertTrue(owner.is_active)

	def test_owner_cannot_change_accounts_in_another_shop(self):
		self.client.post(
			"/api/auth/register/",
			self.registration,
			format="json",
		)
		owner = User.objects.get(email=self.registration["email"])
		other_shop = Shop.objects.create(
			client_id=uuid.uuid4(),
			name="Other Shop",
		)
		other_account = User.objects.create_user(
			username="other-cashier@example.test",
			email="other-cashier@example.test",
			password="A-Strong-Passphrase-8391",
			first_name="Other Cashier",
			role=User.Role.CASHIER,
			shop=other_shop,
		)
		self.client.force_authenticate(user=owner)

		deactivate = self.client.patch(
			f"/api/auth/accounts/{other_account.pk}/",
			{"is_active": False},
			format="json",
		)
		delete = self.client.delete(
			f"/api/auth/accounts/{other_account.pk}/"
		)

		self.assertEqual(deactivate.status_code, status.HTTP_404_NOT_FOUND)
		self.assertEqual(delete.status_code, status.HTTP_404_NOT_FOUND)
		other_account.refresh_from_db()
		self.assertTrue(other_account.is_active)
