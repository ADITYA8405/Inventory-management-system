"""The Django admin can't change stock, including the new adjustment movements."""

from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.inventory.services import Adjustment, adjust_stock
from apps.sales.tests.factories import add_stock, make_product, stock_of

BALANCES = "/admin/inventory/stockbalance/"
MOVEMENTS = "/admin/inventory/stockmovement/"


class InventoryAdminProtectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.cola = make_product("COLA-1")
        add_stock(cls.cola, 10, cls.admin)
        cls.adjustment = adjust_stock(product=cls.cola, direction=Adjustment.DECREASE, quantity=2,
                                      reason="Damaged", user=cls.admin).movement
        cls.balance = StockBalance.objects.get(product=cls.cola)

    def setUp(self):
        self.client.force_login(self.admin)

    def assertStockUnchanged(self):
        self.assertEqual(stock_of(self.cola), 8)
        self.assertEqual(StockMovement.objects.count(), 2)
        self.adjustment.refresh_from_db()
        self.assertEqual((self.adjustment.quantity, self.adjustment.notes), (2, "Damaged"))

    def test_adjustments_are_listed_read_only(self):
        response = self.client.get(MOVEMENTS)
        self.assertContains(response, "Adjustment (decrease)")
        self.assertContains(response, "-2")
        self.assertEqual(self.client.get(f"{MOVEMENTS}?movement_type__exact=adjustment_out").status_code, 200)
        change = self.client.get(f"{MOVEMENTS}{self.adjustment.pk}/change/")
        self.assertEqual(change.status_code, 200)
        self.assertNotContains(change, 'name="_save"')
        self.assertNotContains(change, 'name="quantity"')

    def test_cannot_add_change_or_delete_stock(self):
        self.assertEqual(self.client.post(f"{BALANCES}add/",
                                          {"product": self.cola.pk, "quantity": 99}).status_code, 403)
        self.assertEqual(self.client.post(f"{BALANCES}{self.balance.pk}/change/",
                                          {"quantity": 999}).status_code, 403)
        self.assertEqual(self.client.post(f"{MOVEMENTS}add/", {
            "product": self.cola.pk, "movement_type": "adjustment_in", "quantity": 50,
            "notes": "sneaky", "created_by": self.admin.pk}).status_code, 403)
        self.assertEqual(self.client.post(f"{MOVEMENTS}{self.adjustment.pk}/change/",
                                          {"quantity": 1, "notes": "edited"}).status_code, 403)
        for path in (f"{BALANCES}{self.balance.pk}/delete/", f"{MOVEMENTS}{self.adjustment.pk}/delete/"):
            self.assertEqual(self.client.post(path, {"post": "yes"}).status_code, 403)
        self.assertStockUnchanged()

    def test_no_bulk_actions(self):
        for base, obj in ((BALANCES, self.balance), (MOVEMENTS, self.adjustment)):
            with self.subTest(base=base):
                self.assertNotContains(self.client.get(base), 'name="action"')
                self.client.post(base, {"action": "delete_selected", "_selected_action": [obj.pk],
                                        "post": "yes"})
        self.assertStockUnchanged()

    def test_superuser_cannot_edit_stock_either(self):
        root = make_user("root", is_superuser=True)
        self.client.force_login(root)
        self.assertEqual(self.client.post(f"{BALANCES}{self.balance.pk}/change/",
                                          {"quantity": 999}).status_code, 403)
        self.assertEqual(self.client.get(f"{MOVEMENTS}add/").status_code, 403)
        self.assertStockUnchanged()

    def test_sales_employee_cannot_reach_admin(self):
        self.client.force_login(self.seller)
        for path in (BALANCES, MOVEMENTS, f"{BALANCES}{self.balance.pk}/change/"):
            with self.subTest(path=path):
                response = self.client.post(path, {"quantity": 999})
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/login/", response.url)
        self.assertStockUnchanged()


class AdjustmentPermissionTests(TestCase):
    def test_role_permissions(self):
        admin = make_user("admin1", role=ADMINISTRATOR)
        seller = make_user("seller1", role=SALES_EMPLOYEE)
        self.assertTrue(admin.has_perm("inventory.adjust_stockbalance"))
        self.assertTrue(admin.has_perm("inventory.view_stockmovement"))
        self.assertFalse(seller.has_perm("inventory.adjust_stockbalance"))
        self.assertFalse(seller.has_perm("inventory.view_stockmovement"))
        self.assertFalse(seller.has_perm("inventory.view_stockbalance"))
        self.assertTrue(seller.has_perm("products.view_product"))  # what grants stock visibility
        for perm in ("add_stockbalance", "change_stockbalance", "delete_stockbalance",
                     "add_stockmovement", "change_stockmovement", "delete_stockmovement"):
            self.assertFalse(admin.has_perm(f"inventory.{perm}"), perm)
