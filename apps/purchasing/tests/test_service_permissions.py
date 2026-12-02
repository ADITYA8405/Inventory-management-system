"""submit_purchase_order() and receive_purchase_order() check permissions themselves."""

from decimal import Decimal

from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.purchasing.models import PurchaseOrder
from apps.purchasing.services import receive_purchase_order, submit_purchase_order

from .factories import make_order, make_product, make_supplier

S = PurchaseOrder.Status


class PurchasingServicePermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.inactive_admin = make_user("admin2", role=ADMINISTRATOR, is_active=False)
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.00"))
        cls.supplier = make_supplier()

    def unauthorized(self):
        return (self.seller, self.no_role, self.inactive_admin)

    def test_unauthorized_users_cannot_submit(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)])
        for user in self.unauthorized():
            with self.subTest(user=user.username), self.assertRaises(PermissionDenied):
                submit_purchase_order(order, user)
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)

    def test_unauthorized_users_cannot_receive(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)], submit=True)
        item = order.items.get()
        for user in self.unauthorized():
            with self.subTest(user=user.username), self.assertRaises(PermissionDenied):
                receive_purchase_order(order, {item.pk: 5}, user)
        order.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual((order.status, item.quantity_received), (S.SUBMITTED, 0))
        self.assertFalse(StockBalance.objects.exists())
        self.assertFalse(StockMovement.objects.exists())

    def test_permissions_are_checked_separately(self):
        # Allowed to edit/submit orders but not to receive goods.
        clerk = make_user("clerk")
        clerk.user_permissions.add(Permission.objects.get(
            content_type__app_label="purchasing", codename="change_purchaseorder"))
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 2)])
        submit_purchase_order(order, clerk)
        order.refresh_from_db()
        self.assertEqual(order.status, S.SUBMITTED)
        with self.assertRaises(PermissionDenied):
            receive_purchase_order(order, {order.items.get().pk: 2}, clerk)

    def test_administrator_can_submit_and_receive(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)])
        submit_purchase_order(order, self.admin)
        movements = receive_purchase_order(order, {order.items.get().pk: 5}, self.admin)
        order.refresh_from_db()
        self.assertEqual(order.status, S.RECEIVED)
        self.assertEqual([(m.quantity, m.created_by) for m in movements], [(5, self.admin)])
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 5)
