"""POST /aiflow/user/manage: the backend syncs users with only their id, and
chat must accept that without username, email or password."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework.test import APIClient

from aiflow.core.database.users import get_or_create_user

URL = "/aiflow/user/manage"


class UserManageCreateTest(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_create_with_only_user_id(self):
        response = self.client.post(URL, {"action": "create", "user_id": 4140}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "created")
        user = User.objects.get(id=4140)
        self.assertEqual(user.username, "user_4140")
        self.assertEqual(user.email, "")
        self.assertFalse(user.has_usable_password())

    def test_create_with_username_and_email(self):
        response = self.client.post(
            URL, {"action": "create", "user_id": 4141, "username": "sam", "email": "sam@example.com"},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        user = User.objects.get(id=4141)
        self.assertEqual((user.username, user.email), ("sam", "sam@example.com"))
        self.assertFalse(user.has_usable_password())

    def test_create_existing_id_is_ok(self):
        User.objects.create(id=4142, username="user_4142")

        response = self.client.post(URL, {"action": "create", "user_id": 4142}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "exists")
        self.assertEqual(response.data["data"]["user_id"], 4142)

    def test_create_with_username_of_another_user_creates_this_id(self):
        User.objects.create(id=10, username="taken")

        response = self.client.post(
            URL, {"action": "create", "user_id": 4143, "username": "taken"}, format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "created")
        self.assertEqual(response.data["data"]["user_id"], 4143)
        self.assertEqual(User.objects.get(id=4143).username, "user_4143")
        self.assertEqual(User.objects.get(id=10).username, "taken")

    def test_create_with_blank_email_is_ok(self):
        response = self.client.post(
            URL, {"action": "create", "user_id": 4144, "email": ""}, format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)

    def test_create_without_user_id_is_rejected(self):
        response = self.client.post(URL, {"action": "create"}, format="json")

        self.assertEqual(response.status_code, 400)


class UserManageUpdateTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create(id=4150, username="user_4150", email="old@example.com")

    def test_update_with_only_user_id_is_a_no_op(self):
        response = self.client.post(URL, {"action": "update", "user_id": 4150}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["status"], "updated")
        self.user.refresh_from_db()
        self.assertEqual((self.user.username, self.user.email), ("user_4150", "old@example.com"))

    def test_update_changes_given_fields(self):
        response = self.client.post(
            URL, {"action": "update", "user_id": 4150, "username": "sam", "email": "new@example.com"},
            format="json",
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertEqual((self.user.username, self.user.email), ("sam", "new@example.com"))


class SessionCreatedUserPasswordTest(TestCase):
    def test_user_created_at_session_start_has_no_usable_password(self):
        with patch("aiflow.core.database.users.get_user_from_redis", return_value=None):
            from asgiref.sync import async_to_sync
            _, user = async_to_sync(get_or_create_user)(4160, "tok")

        self.assertEqual(user.username, "user_4160")
        self.assertFalse(user.has_usable_password())
