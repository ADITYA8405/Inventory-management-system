from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.models import User
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.purchasing.models import PurchaseOrder
from apps.purchasing.services import receive_purchase_order

from .factories import make_order, make_product, make_supplier

ORDERS = "/admin/purchasing/purchaseorder/"
BALANCES = "/admin/inventory/stockbalance/"
MOVEMENTS = "/admin/inventory/stockmovement/"


class PurchasingAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.00"))
        cls.order = make_order(cls.admin, supplier=make_supplier(), lines=[(cls.cola, 5)], submit=True)
        receive_purchase_order(cls.order, {cls.order.items.get().pk: 2}, cls.admin)
        cls.balance = StockBalance.objects.get()
        cls.movement = StockMovement.objects.get()

    def setUp(self):
        self.client.force_login(self.admin)

    def test_administrator_can_view_lists_and_records(self):
        for path in (ORDERS, f"{ORDERS}?status__exact=partially_received", f"{ORDERS}?q=Acme",
                     f"{ORDERS}{self.order.pk}/change/", BALANCES, f"{BALANCES}{self.balance.pk}/change/",
                     MOVEMENTS, f"{MOVEMENTS}{self.movement.pk}/change/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_no_add_or_delete(self):
        for base, obj in ((ORDERS, self.order), (BALANCES, self.balance), (MOVEMENTS, self.movement)):
            with self.subTest(base=base):
                self.assertEqual(self.client.get(f"{base}add/").status_code, 403)
                self.assertEqual(self.client.get(f"{base}{obj.pk}/delete/").status_code, 403)

    def test_change_posts_are_rejected(self):
        response = self.client.post(f"{ORDERS}{self.order.pk}/change/",
                                    {"status": "received", "notes": "hacked"})
        self.assertEqual(response.status_code, 403)
        response = self.client.post(f"{BALANCES}{self.balance.pk}/change/", {"quantity": "999"})
        self.assertEqual(response.status_code, 403)
        self.order.refresh_from_db()
        self.balance.refresh_from_db()
        self.assertEqual(self.order.status, PurchaseOrder.Status.PARTIALLY_RECEIVED)
        self.assertEqual(self.balance.quantity, 2)

    def test_no_bulk_actions_offered_or_runnable(self):
        for base, obj in ((ORDERS, self.order), (BALANCES, self.balance), (MOVEMENTS, self.movement)):
            with self.subTest(base=base):
                self.assertNotContains(self.client.get(base), 'name="action"')
                self.client.post(base, {"action": "delete_selected", "_selected_action": [obj.pk],
                                        "post": "yes"})
                self.assertTrue(type(obj).objects.filter(pk=obj.pk).exists())

    def test_change_page_is_read_only(self):
        response = self.client.get(f"{ORDERS}{self.order.pk}/change/")
        self.assertNotContains(response, 'name="_save"')
        self.assertNotContains(response, 'name="notes"')

    def test_sales_employee_cannot_reach_admin(self):
        self.client.force_login(self.seller)
        for path in (ORDERS, BALANCES, MOVEMENTS):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/login/", response.url)

    def test_role_permissions(self):
        def perms(role):
            return set(Group.objects.get(name=role).permissions.filter(
                content_type__app_label__in=["purchasing", "inventory"]
            ).values_list("content_type__app_label", "codename"))

        self.assertEqual(perms(ADMINISTRATOR), {
            ("purchasing", "view_purchaseorder"), ("purchasing", "add_purchaseorder"),
            ("purchasing", "change_purchaseorder"), ("purchasing", "receive_purchaseorder"),
            ("purchasing", "view_purchaseorderitem"),
            ("inventory", "view_stockbalance"), ("inventory", "view_stockmovement"),
            ("inventory", "adjust_stockbalance"),  # Phase 8: controlled adjustments only
        })
        self.assertEqual(perms(SALES_EMPLOYEE), set())
        self.assertFalse(any(c.startswith("delete_") for _, c in perms(ADMINISTRATOR)))

    def test_user_admin_protection_unchanged(self):
        root = User.objects.create_superuser("root", "root@example.com", "x-Test-pass-1!")
        self.assertNotEqual(self.client.get(f"/admin/accounts/user/{root.pk}/change/").status_code, 200)
