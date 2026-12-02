from django.contrib.auth.models import Group
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.models import User

from .helpers import PASSWORD, make_user

USERS = "/admin/accounts/user/"
GROUPS = "/admin/auth/group/"


class AdminAccessTests(TestCase):
    def test_sales_employee_cannot_access_admin(self):
        self.client.force_login(make_user("seller1", role=SALES_EMPLOYEE))
        for url in ("/admin/", USERS, f"{USERS}add/"):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertTrue(response.url.startswith("/admin/login/"), url)

    def test_sales_employee_cannot_log_in_to_admin(self):
        make_user("seller1", role=SALES_EMPLOYEE)
        response = self.client.post(
            "/admin/login/", {"username": "seller1", "password": PASSWORD, "next": "/admin/"}
        )
        self.assertEqual(response.status_code, 200)  # form redisplayed with error
        self.assertNotEqual(self.client.get("/admin/").status_code, 200)

    def test_administrator_can_manage_users_and_view_groups(self):
        self.client.force_login(make_user("admin1", role=ADMINISTRATOR))
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertEqual(self.client.get(USERS).status_code, 200)
        self.assertEqual(self.client.get(f"{USERS}add/").status_code, 200)
        self.assertEqual(self.client.get(GROUPS).status_code, 200)

    def test_administrator_cannot_edit_groups_or_delete_users(self):
        self.client.force_login(make_user("admin1", role=ADMINISTRATOR))
        seller = make_user("seller1", role=SALES_EMPLOYEE)
        group = Group.objects.get(name=SALES_EMPLOYEE)
        self.assertEqual(self.client.get(f"{GROUPS}add/").status_code, 403)
        self.assertEqual(self.client.get(f"{USERS}{seller.pk}/delete/").status_code, 403)
        # Group change page is view-only (no save button).
        response = self.client.get(f"{GROUPS}{group.pk}/change/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="_save"')

    def test_staff_without_administrator_permissions_is_refused(self):
        staff = make_user("staffonly")
        staff.is_staff = True
        staff.save()
        self.client.force_login(staff)
        self.assertEqual(self.client.get("/admin/").status_code, 200)  # empty index
        self.assertEqual(self.client.get(USERS).status_code, 403)
        self.assertEqual(self.client.get(GROUPS).status_code, 403)

    def test_administrator_without_staff_flag_is_refused(self):
        admin = make_user("admin1", role=ADMINISTRATOR)
        admin.is_staff = False
        admin.save()
        self.client.force_login(admin)
        response = self.client.get(USERS)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/admin/login/"))


class EmployeeManagementTests(TestCase):
    def setUp(self):
        self.admin = make_user("admin1", role=ADMINISTRATOR)
        self.client.force_login(self.admin)
        self.admin_group = Group.objects.get(name=ADMINISTRATOR)
        self.sales_group = Group.objects.get(name=SALES_EMPLOYEE)

    def add_user(self, username, group, **extra):
        data = {
            "username": username,
            "first_name": "Test",
            "last_name": "User",
            "email": f"{username}@example.com",
            "groups": [group.pk],
            "usable_password": "true",
            "password1": PASSWORD,
            "password2": PASSWORD,
            **extra,
        }
        return self.client.post(f"{USERS}add/", data)

    def change_data(self, user, **overrides):
        data = {
            "username": user.username,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "email": user.email,
            "groups": [g.pk for g in user.groups.all()],
            "is_active": "on" if user.is_active else "",
        }
        data.update(overrides)
        return {k: v for k, v in data.items() if v != ""}

    def test_administrator_creates_sales_employee(self):
        response = self.add_user("newseller", self.sales_group)
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="newseller")
        self.assertTrue(user.check_password(PASSWORD))
        self.assertNotEqual(user.password, PASSWORD)
        self.assertEqual(list(user.groups.values_list("name", flat=True)), [SALES_EMPLOYEE])
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_administrator_creates_administrator_with_staff_access(self):
        self.add_user("newadmin", self.admin_group)
        user = User.objects.get(username="newadmin")
        self.assertTrue(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_changing_role_updates_staff_status(self):
        user = make_user("promoted", role=SALES_EMPLOYEE)
        self.client.post(f"{USERS}{user.pk}/change/", self.change_data(user, groups=[self.admin_group.pk]))
        user.refresh_from_db()
        self.assertTrue(user.is_staff)
        self.client.post(f"{USERS}{user.pk}/change/", self.change_data(user, groups=[self.sales_group.pk]))
        user.refresh_from_db()
        self.assertFalse(user.is_staff)

    def test_user_cannot_hold_both_roles(self):
        response = self.add_user("both", self.sales_group, groups=[self.sales_group.pk, self.admin_group.pk])
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Assign only one role")
        self.assertFalse(User.objects.filter(username="both").exists())

    def test_deactivating_employee_blocks_login_and_keeps_account(self):
        seller = make_user("leaver", role=SALES_EMPLOYEE)
        response = self.client.post(f"{USERS}{seller.pk}/change/", self.change_data(seller, is_active=""))
        self.assertEqual(response.status_code, 302)
        seller.refresh_from_db()
        self.assertFalse(seller.is_active)
        self.client.logout()
        self.client.post("/accounts/login/", {"username": "leaver", "password": PASSWORD})
        self.assertRedirects(self.client.get("/"), "/accounts/login/?next=/")

    def test_administrator_cannot_grant_superuser_or_direct_permissions(self):
        seller = make_user("seller1", role=SALES_EMPLOYEE)
        page = self.client.get(f"{USERS}{seller.pk}/change/")
        self.assertNotContains(page, 'name="is_superuser"')
        self.assertNotContains(page, 'name="user_permissions"')
        self.assertNotContains(page, 'name="is_staff"')
        response = self.client.post(
            f"{USERS}{seller.pk}/change/",
            self.change_data(
                seller, first_name="Changed", is_superuser="on", is_staff="on", user_permissions=["1"]
            ),
        )
        self.assertEqual(response.status_code, 302)  # the save itself succeeded
        seller.refresh_from_db()
        self.assertEqual(seller.first_name, "Changed")
        self.assertFalse(seller.is_superuser)
        self.assertFalse(seller.is_staff)
        self.assertFalse(seller.user_permissions.exists())

    def test_administrator_cannot_escalate_own_account(self):
        response = self.client.post(
            f"{USERS}{self.admin.pk}/change/", self.change_data(self.admin, is_superuser="on")
        )
        self.assertEqual(response.status_code, 302)
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.is_superuser)

    def test_administrator_cannot_see_or_modify_superusers(self):
        root = User.objects.create_superuser("root", "root@example.com", "x-Test-pass-1!")
        self.assertNotContains(self.client.get(USERS), "root@example.com")
        self.assertNotEqual(self.client.get(f"{USERS}{root.pk}/change/").status_code, 200)
        response = self.client.post(
            f"{USERS}{root.pk}/password/",
            {"password1": "Hijack-pass-123!", "password2": "Hijack-pass-123!"},
        )
        self.assertEqual(response.status_code, 404)
        root.refresh_from_db()
        self.assertTrue(root.check_password("x-Test-pass-1!"))

    def test_administrator_can_only_assign_role_groups(self):
        other = Group.objects.create(name="Privileged")
        response = self.add_user("sneaky", other)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="sneaky").exists())

    def test_administrator_resets_employee_password_with_hashing(self):
        seller = make_user("seller1", role=SALES_EMPLOYEE)
        response = self.client.post(
            f"{USERS}{seller.pk}/password/",
            {"usable_password": "true", "password1": "New-test-pass-555!", "password2": "New-test-pass-555!"},
        )
        self.assertEqual(response.status_code, 302)
        seller.refresh_from_db()
        self.assertTrue(seller.check_password("New-test-pass-555!"))

    def test_superuser_still_has_full_control(self):
        root = User.objects.create_superuser("root", "root@example.com", "x-Test-pass-1!")
        self.client.force_login(root)
        page = self.client.get(f"{USERS}{self.admin.pk}/change/")
        self.assertContains(page, 'name="is_superuser"')
        self.assertEqual(self.client.get(f"{GROUPS}add/").status_code, 200)
