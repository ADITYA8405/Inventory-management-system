from decimal import Decimal

from django.contrib.auth.models import Group
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.sales.models import SalesOrder

from .factories import add_stock, make_product, make_sale, stock_of

ORDERS = "/admin/sales/salesorder/"
MOVEMENTS = "/admin/inventory/stockmovement/"


class SalesAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.cola = make_product("COLA-1", selling_price=Decimal("20.00"))
        add_stock(cls.cola, 10, cls.admin)
        cls.order = make_sale(cls.seller, lines=[(cls.cola, 3)], confirm=True)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_read_only_views(self):
        for path in (ORDERS, f"{ORDERS}?status__exact=confirmed", f"{ORDERS}?q=seller1",
                     f"{ORDERS}{self.order.pk}/change/", MOVEMENTS):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
        movements = self.client.get(MOVEMENTS)
        self.assertContains(movements, self.order.number)
        self.assertContains(movements, "-3")

    def test_admin_cannot_add_change_delete_or_bulk_act(self):
        self.assertEqual(self.client.get(f"{ORDERS}add/").status_code, 403)
        self.assertEqual(self.client.get(f"{ORDERS}{self.order.pk}/delete/").status_code, 403)
        response = self.client.post(f"{ORDERS}{self.order.pk}/change/", {"status": "draft"})
        self.assertEqual(response.status_code, 403)
        self.assertNotContains(self.client.get(ORDERS), 'name="action"')
        self.client.post(ORDERS, {"action": "delete_selected", "_selected_action": [self.order.pk],
                                  "post": "yes"})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, SalesOrder.Status.CONFIRMED)
        self.assertEqual(stock_of(self.cola), 7)
        balance = StockBalance.objects.get()
        self.assertEqual(self.client.post(f"/admin/inventory/stockbalance/{balance.pk}/change/",
                                          {"quantity": "999"}).status_code, 403)
        self.assertEqual(stock_of(self.cola), 7)

    def test_sales_employee_cannot_reach_admin(self):
        self.client.force_login(self.seller)
        for path in (ORDERS, MOVEMENTS):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/login/", response.url)

    def test_role_permissions(self):
        def perms(role):
            return set(Group.objects.get(name=role).permissions.filter(
                content_type__app_label="sales").values_list("codename", flat=True))

        self.assertEqual(perms(ADMINISTRATOR), {
            "view_salesorder", "add_salesorder", "change_salesorder", "confirm_salesorder",
            "cancel_salesorder", "view_all_salesorders", "view_salesorderitem",
        })
        self.assertEqual(perms(SALES_EMPLOYEE), {
            "view_salesorder", "add_salesorder", "change_salesorder", "confirm_salesorder",
        })
        for role in (ADMINISTRATOR, SALES_EMPLOYEE):
            self.assertFalse({p for p in perms(role) if p.startswith("delete_")})
        self.assertEqual(StockMovement.objects.filter(movement_type="sale").count(), 1)
