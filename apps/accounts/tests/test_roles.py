from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.views import View

from apps.accounts.constants import (
    ADMINISTRATOR,
    ADMINISTRATOR_PERMISSIONS,
    ROLE_GROUP_NAMES,
    SALES_EMPLOYEE,
    SALES_EMPLOYEE_PERMISSIONS,
)
from apps.accounts.models import User
from apps.accounts.permissions import (
    RoleRequiredMixin,
    administrator_required,
    get_role_names,
    has_role,
    is_administrator,
    is_sales_employee,
    role_required,
    sales_employee_required,
)
from apps.accounts.signals import setup_role_groups

from .helpers import make_user


def ok_view(request):
    return HttpResponse("ok")


class AdminOnlyView(RoleRequiredMixin, View):
    required_roles = (ADMINISTRATOR,)

    def get(self, request):
        return HttpResponse("ok")


class RoleMembershipTests(TestCase):
    def setUp(self):
        self.admin = make_user("admin1", role=ADMINISTRATOR)
        self.seller = make_user("seller1", role=SALES_EMPLOYEE)

    def test_administrator_membership_is_recognized(self):
        self.assertTrue(is_administrator(self.admin))
        self.assertFalse(is_sales_employee(self.admin))
        self.assertEqual(get_role_names(self.admin), [ADMINISTRATOR])

    def test_sales_employee_membership_is_recognized(self):
        self.assertTrue(is_sales_employee(self.seller))
        self.assertFalse(is_administrator(self.seller))
        self.assertEqual(get_role_names(self.seller), [SALES_EMPLOYEE])

    def test_staff_status_follows_role(self):
        self.assertTrue(self.admin.is_staff)
        self.assertFalse(self.admin.is_superuser)
        self.assertFalse(self.seller.is_staff)

    def test_superuser_is_not_a_business_role(self):
        root = User.objects.create_superuser("root", "root@example.com", "x-Test-pass-1!")
        self.assertFalse(is_administrator(root))
        self.assertFalse(is_sales_employee(root))

    def test_inactive_and_anonymous_users_hold_no_role(self):
        self.seller.is_active = False
        self.seller.save()
        self.assertFalse(is_sales_employee(self.seller))
        self.assertFalse(has_role(AnonymousUser(), *ROLE_GROUP_NAMES))


class RoleDecoratorTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.admin = make_user("admin1", role=ADMINISTRATOR)
        self.seller = make_user("seller1", role=SALES_EMPLOYEE)

    def call(self, view, user):
        request = self.factory.get("/protected/")
        request.user = user
        return view(request)

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.call(administrator_required(ok_view), AnonymousUser())
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/accounts/login/?next="))

    def test_administrator_required(self):
        view = administrator_required(ok_view)
        self.assertEqual(self.call(view, self.admin).status_code, 200)
        with self.assertRaises(PermissionDenied):
            self.call(view, self.seller)

    def test_sales_employee_required(self):
        view = sales_employee_required(ok_view)
        self.assertEqual(self.call(view, self.seller).status_code, 200)
        with self.assertRaises(PermissionDenied):
            self.call(view, self.admin)

    def test_role_required_accepts_any_listed_role(self):
        view = role_required(ADMINISTRATOR, SALES_EMPLOYEE)(ok_view)
        self.assertEqual(self.call(view, self.admin).status_code, 200)
        self.assertEqual(self.call(view, self.seller).status_code, 200)
        with self.assertRaises(PermissionDenied):
            self.call(view, make_user("norole"))

    def test_role_required_needs_a_role(self):
        with self.assertRaises(ValueError):
            role_required()

    def test_role_required_mixin(self):
        view = AdminOnlyView.as_view()
        self.assertEqual(self.call(view, self.admin).status_code, 200)
        self.assertEqual(self.call(view, AnonymousUser()).status_code, 302)
        with self.assertRaises(PermissionDenied):
            self.call(view, self.seller)

    def test_permission_denied_renders_403_page(self):
        from django.views.defaults import permission_denied

        request = self.factory.get("/")
        request.user = self.seller
        response = permission_denied(request, PermissionDenied())
        self.assertEqual(response.status_code, 403)
        self.assertIn(b"Access denied", response.content)


class RoleGroupSetupTests(TestCase):
    def perm_keys(self, group_name):
        return set(
            Group.objects.get(name=group_name).permissions.values_list(
                "content_type__app_label", "codename"
            )
        )

    def test_administrator_has_exactly_the_account_management_permissions(self):
        self.assertEqual(self.perm_keys(ADMINISTRATOR), set(ADMINISTRATOR_PERMISSIONS))

    def test_administrator_cannot_delete_users_or_edit_groups(self):
        admin = make_user("admin1", role=ADMINISTRATOR)
        self.assertTrue(admin.has_perm("accounts.change_user"))
        for perm in ("accounts.delete_user", "auth.change_group", "auth.add_group",
                     "auth.delete_group", "auth.change_permission"):
            self.assertFalse(admin.has_perm(perm), perm)

    def test_sales_employee_has_only_view_permissions(self):
        # Exceptions: registering customers (Phase 5) and creating, editing
        # and confirming their own sales orders (Phase 7). Never cancelling
        # sales, seeing others' sales, or anything touching stock directly.
        self.assertEqual(self.perm_keys(SALES_EMPLOYEE), set(SALES_EMPLOYEE_PERMISSIONS))
        perms = make_user("seller1", role=SALES_EMPLOYEE).get_all_permissions()
        self.assertTrue(perms)
        non_view = {p for p in perms if not p.split(".")[1].startswith("view_")}
        self.assertEqual(non_view, {"parties.add_customer", "sales.add_salesorder",
                                    "sales.change_salesorder", "sales.confirm_salesorder"})
        self.assertFalse({p for p in perms if p.startswith("inventory.")})

    def test_no_role_is_granted_delete_permissions(self):
        for name in ROLE_GROUP_NAMES:
            codenames = {codename for _, codename in self.perm_keys(name)}
            self.assertFalse([c for c in codenames if c.startswith("delete_")], name)

    def test_setup_tolerates_apps_that_are_not_migrated_yet(self):
        """`migrate accounts` alone on a fresh DB must not crash post_migrate."""
        from django.db import connection
        from django.db.migrations.loader import MigrationLoader

        state = MigrationLoader(connection).project_state(("accounts", "0002_create_role_groups"))
        setup_role_groups(apps=state.apps)  # products not in this state: skipped, no error
        self.assertEqual(self.perm_keys(ADMINISTRATOR), set(ADMINISTRATOR_PERMISSIONS))

    def test_setup_is_idempotent(self):
        before_groups = Group.objects.count()
        before_perms = {name: self.perm_keys(name) for name in ROLE_GROUP_NAMES}
        setup_role_groups()
        setup_role_groups()
        self.assertEqual(Group.objects.count(), before_groups)
        self.assertEqual(Group.objects.filter(name__in=ROLE_GROUP_NAMES).count(), 2)
        self.assertEqual({name: self.perm_keys(name) for name in ROLE_GROUP_NAMES}, before_perms)

    def test_setup_recreates_missing_group_and_permissions(self):
        Group.objects.filter(name=ADMINISTRATOR).delete()
        setup_role_groups()
        self.assertEqual(self.perm_keys(ADMINISTRATOR), set(ADMINISTRATOR_PERMISSIONS))

    def test_setup_does_not_remove_manually_granted_permissions(self):
        extra = Permission.objects.get(content_type__app_label="auth", codename="view_permission")
        Group.objects.get(name=SALES_EMPLOYEE).permissions.add(extra)
        setup_role_groups()
        self.assertIn(("auth", "view_permission"), self.perm_keys(SALES_EMPLOYEE))
