from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.purchasing.models import PurchaseOrder
from apps.purchasing.services import receive_purchase_order, submit_purchase_order

from .factories import make_order, make_product, make_supplier

S = PurchaseOrder.Status


class LifecycleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.supplier = make_supplier()
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.00"))
        cls.chips = make_product("CHIP-1", cost_price=Decimal("4.00"))

    def test_draft_can_be_edited(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 1)])
        order.notes = "Call before delivery"
        order.full_clean()
        order.save()
        item = order.items.get()
        item.quantity_ordered = 5
        item.full_clean()
        item.save()

    def test_submission_requires_an_item(self):
        order = make_order(self.admin, supplier=self.supplier)
        with self.assertRaises(ValidationError) as ctx:
            submit_purchase_order(order, self.admin)
        self.assertEqual(ctx.exception.error_list[0].code, "no_items")
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)

    def test_submit_changes_status_but_not_stock(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)])
        submit_purchase_order(order, self.admin)
        order.refresh_from_db()
        self.assertEqual(order.status, S.SUBMITTED)
        self.assertFalse(StockBalance.objects.exists())
        self.assertFalse(StockMovement.objects.exists())

    def test_submission_requires_active_supplier_and_products(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)])
        self.supplier.is_active = False
        self.supplier.save()
        self.cola.is_active = False
        self.cola.save()
        with self.assertRaises(ValidationError) as ctx:
            submit_purchase_order(order, self.admin)
        codes = {e.code for e in ctx.exception.error_list}
        self.assertEqual(codes, {"supplier_inactive", "product_inactive"})
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)

    def test_submission_locks_order_details(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)], submit=True)
        order.notes = "changed"
        with self.assertRaises(ValidationError) as ctx:
            order.full_clean()
        self.assertIn("Only draft purchase orders can be edited.",
                      ctx.exception.message_dict["__all__"])
        item = order.items.get()
        item.unit_cost = Decimal("1.00")
        with self.assertRaises(ValidationError):
            item.full_clean()

    def test_cannot_submit_twice(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)], submit=True)
        with self.assertRaises(ValidationError) as ctx:
            submit_purchase_order(order, self.admin)
        self.assertEqual(ctx.exception.error_list[0].code, "not_draft")

    def test_transition_table(self):
        order = PurchaseOrder(status=S.DRAFT)
        self.assertTrue(order.can_transition_to(S.SUBMITTED))
        for target in (S.PARTIALLY_RECEIVED, S.RECEIVED, S.DRAFT):
            self.assertFalse(order.can_transition_to(target), target)
        order.status = S.SUBMITTED
        self.assertTrue(order.can_transition_to(S.PARTIALLY_RECEIVED))
        self.assertTrue(order.can_transition_to(S.RECEIVED))
        self.assertFalse(order.can_transition_to(S.DRAFT))
        order.status = S.PARTIALLY_RECEIVED
        self.assertTrue(order.can_transition_to(S.RECEIVED))
        self.assertFalse(order.can_transition_to(S.SUBMITTED))
        self.assertFalse(order.can_transition_to(S.DRAFT))
        order.status = S.RECEIVED
        for target in S.values:
            self.assertFalse(order.can_transition_to(target), target)
        with self.assertRaises(ValidationError):
            order.transition_to(S.SUBMITTED)

    def test_full_lifecycle(self):
        order = make_order(self.admin, supplier=self.supplier,
                           lines=[(self.cola, 5), (self.chips, 2)], submit=True)
        items = {i.product_id: i for i in order.items.all()}
        receive_purchase_order(order, {items[self.cola.pk].pk: 3}, self.admin)
        order.refresh_from_db()
        self.assertEqual(order.status, S.PARTIALLY_RECEIVED)
        receive_purchase_order(order, {items[self.cola.pk].pk: 2, items[self.chips.pk].pk: 2},
                               self.admin)
        order.refresh_from_db()
        self.assertEqual(order.status, S.RECEIVED)
        with self.assertRaises(ValidationError) as ctx:
            receive_purchase_order(order, {items[self.cola.pk].pk: 1}, self.admin)
        self.assertEqual(ctx.exception.error_list[0].code, "not_receivable")

    def test_deactivation_after_submission_does_not_block_receiving(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 4)], submit=True)
        self.supplier.is_active = False
        self.supplier.save()
        self.cola.is_active = False
        self.cola.save()
        receive_purchase_order(order, {order.items.get().pk: 4}, self.admin)
        order.refresh_from_db()
        self.assertEqual(order.status, S.RECEIVED)
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 4)
