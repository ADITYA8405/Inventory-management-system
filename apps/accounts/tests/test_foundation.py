from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User


class UserModelTests(TestCase):
    def test_auth_user_model_is_custom_user(self):
        self.assertIs(get_user_model(), User)

    def test_create_user_hashes_password(self):
        user = User.objects.create_user(username="clerk", password="s3cure-pass!")
        self.assertTrue(user.check_password("s3cure-pass!"))
        self.assertNotEqual(user.password, "s3cure-pass!")
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_user_registered_in_admin(self):
        self.assertIn(User, admin.site._registry)


class RoleGroupTests(TestCase):
    def test_role_groups_created_by_migration(self):
        names = set(Group.objects.values_list("name", flat=True))
        self.assertTrue({"Administrator", "Sales Employee"} <= names)

    def test_user_can_be_assigned_role(self):
        user = User.objects.create_user(username="seller", password="s3cure-pass!")
        user.groups.add(Group.objects.get(name="Sales Employee"))
        self.assertTrue(user.groups.filter(name="Sales Employee").exists())


class AdminSmokeTests(TestCase):
    def test_admin_login_page_loads(self):
        response = self.client.get(reverse("admin:login"))
        self.assertEqual(response.status_code, 200)

    def test_admin_user_changelist_works_for_superuser(self):
        superuser = User.objects.create_superuser(
            username="root", email="root@example.com", password="s3cure-pass!"
        )
        self.client.force_login(superuser)
        response = self.client.get(reverse("admin:accounts_user_changelist"))
        self.assertEqual(response.status_code, 200)
