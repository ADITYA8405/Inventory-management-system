from decimal import Decimal
from unittest import mock

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockMovement
from apps.inventory.services import InsufficientStock, stock_out
from apps.sales.models import SalesOrder
from apps.sales.services import cancel_sales_order, confirm_sales_order

from .factories import add_stock, make_customer, make_product, make_sale, stock_of

S = SalesOrder.Status
SALE = StockMovement.Type.SALE
REVERSAL = StockMovement.Type.SALE_CANCELLATION


class SalesServiceTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.other_seller = make_user("seller2", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.customer = make_customer()
        cls.cola = make_product("COLA-1", selling_price=Decimal("20.00"))
        cls.chips = make_product("CHIP-1", selling_price=Decimal("5.00"))
        add_stock(cls.cola, 10, cls.admin)
        add_stock(cls.chips, 4, cls.admin)

    def sale_movements(self):
        return StockMovement.objects.filter(movement_type__in=[SALE, REVERSAL])


class DraftTests(SalesServiceTestCase):
    def test_draft_does_not_change_stock(self):
        order = make_sale(self.seller, lines=[(self.cola, 10), (self.chips, 4)])
        order.items.filter(product=self.cola).update(quantity=9)
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (10, 4))
        self.assertFalse(self.sale_movements().exists())

    def test_draft_cancellation_does_not_touch_stock(self):
        order = make_sale(self.seller, lines=[(self.cola, 3)])
        cancel_sales_order(order, self.seller)
        order.refresh_from_db()
        self.assertEqual(order.status, S.CANCELLED)
        self.assertEqual((order.cancelled_by, order.confirmed_at), (self.seller, None))
        self.assertEqual(stock_of(self.cola), 10)
        self.assertFalse(self.sale_movements().exists())
        with self.assertRaises(ValidationError):
            confirm_sales_order(order, self.seller)  # cancelled drafts can't be confirmed


class ConfirmTests(SalesServiceTestCase):
    def test_confirm_deducts_stock_and_records_movements(self):
        order = make_sale(self.seller, customer=self.customer,
                          lines=[(self.cola, 3), (self.chips, 4)])
        confirm_sales_order(order, self.seller)
        order.refresh_from_db()
        self.assertEqual(order.status, S.CONFIRMED)
        self.assertEqual(order.confirmed_by, self.seller)
        self.assertIsNotNone(order.confirmed_at)
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (7, 0))
        movements = {m.product_id: m for m in self.sale_movements()}
        self.assertEqual(len(movements), 2)
        cola = movements[self.cola.pk]
        self.assertEqual((cola.movement_type, cola.quantity, cola.signed_quantity), (SALE, 3, -3))
        self.assertEqual(cola.sales_order_item, order.items.get(product=self.cola))
        self.assertIsNone(cola.purchase_order_item)
        self.assertEqual(cola.created_by, self.seller)

    def test_walk_in_sale(self):
        order = make_sale(self.seller, lines=[(self.cola, 1)], confirm=True)
        self.assertIsNone(order.customer)
        self.assertEqual(order.status, S.CONFIRMED)

    def test_confirm_requires_items(self):
        order = make_sale(self.seller)
        with self.assertRaises(ValidationError) as ctx:
            confirm_sales_order(order, self.seller)
        self.assertEqual(ctx.exception.error_list[0].code, "no_items")

    def test_insufficient_stock_rejects_whole_order(self):
        order = make_sale(self.seller, lines=[(self.cola, 2), (self.chips, 5)])
        with self.assertRaises(ValidationError) as ctx:
            confirm_sales_order(order, self.seller)
        self.assertEqual([e.code for e in ctx.exception.error_list], ["insufficient_stock"])
        self.assertIn("only 4 in stock; 5 needed", ctx.exception.messages[0])
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (10, 4))  # cola untouched
        self.assertFalse(self.sale_movements().exists())

    def test_product_never_stocked_is_insufficient(self):
        fresh = make_product("NEW-1")
        order = make_sale(self.seller, lines=[(fresh, 1)])
        with self.assertRaises(ValidationError) as ctx:
            confirm_sales_order(order, self.seller)
        self.assertIn("only 0 in stock", ctx.exception.messages[0])

    def test_inactive_product_or_customer_cannot_be_sold(self):
        customer = make_customer("Later inactive")
        order = make_sale(self.seller, customer=customer, lines=[(self.cola, 1)])
        self.cola.is_active = False
        self.cola.save()
        customer.is_active = False
        customer.save()
        with self.assertRaises(ValidationError) as ctx:
            confirm_sales_order(order, self.seller)
        self.assertEqual({e.code for e in ctx.exception.error_list},
                         {"product_inactive", "customer_inactive"})
        self.assertEqual(stock_of(self.cola), 10)

    def test_confirm_twice_deducts_once(self):
        order = make_sale(self.seller, lines=[(self.cola, 3)], confirm=True)
        with self.assertRaises(ValidationError) as ctx:
            confirm_sales_order(order, self.seller)
        self.assertEqual(ctx.exception.error_list[0].code, "not_draft")
        self.assertEqual(stock_of(self.cola), 7)
        self.assertEqual(self.sale_movements().count(), 1)

    def test_database_blocks_a_second_sale_movement_for_a_line(self):
        order = make_sale(self.seller, lines=[(self.cola, 3)], confirm=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            stock_out(product=self.cola, quantity=3, movement_type=SALE, created_by=self.seller,
                      sales_order_item=order.items.get())
        self.assertEqual(stock_of(self.cola), 7)

    def test_failure_on_second_line_rolls_back_everything(self):
        order = make_sale(self.seller, lines=[(self.cola, 3), (self.chips, 2)])
        real_create = StockMovement.objects.create
        calls = []

        def failing_create(**kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("simulated failure")
            return real_create(**kwargs)

        with mock.patch.object(StockMovement.objects, "create", side_effect=failing_create):
            with self.assertRaises(RuntimeError):
                confirm_sales_order(order, self.seller)
        self.assertEqual(len(calls), 2)  # first line was fully applied before the failure
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (10, 4))
        self.assertFalse(self.sale_movements().exists())

    def test_stock_out_rechecks_even_if_caller_skipped_validation(self):
        with self.assertRaises(InsufficientStock), transaction.atomic():
            stock_out(product=self.chips, quantity=5, movement_type=SALE, created_by=self.admin,
                      sales_order_item=make_sale(self.admin, lines=[(self.chips, 5)]).items.get())
        self.assertEqual(stock_of(self.chips), 4)

    def test_price_snapshot_survives_price_change_and_confirmation(self):
        order = make_sale(self.seller, lines=[(self.cola, 2)])
        self.cola.selling_price = Decimal("99.00")
        self.cola.save()
        confirm_sales_order(order, self.seller)
        line = order.items.get()
        self.assertEqual(line.unit_price, Decimal("20.00"))
        self.assertEqual(order.total, Decimal("40.00"))


class PermissionTests(SalesServiceTestCase):
    def test_seller_cannot_confirm_or_cancel_another_sellers_order(self):
        order = make_sale(self.other_seller, lines=[(self.cola, 1)])
        with self.assertRaises(PermissionDenied):
            confirm_sales_order(order, self.seller)
        with self.assertRaises(PermissionDenied):
            cancel_sales_order(order, self.seller)
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)

    def test_user_without_role_cannot_confirm(self):
        order = make_sale(self.no_role, lines=[(self.cola, 1)])
        with self.assertRaises(PermissionDenied):
            confirm_sales_order(order, self.no_role)
        self.assertEqual(stock_of(self.cola), 10)

    def test_administrator_can_confirm_anyones_draft(self):
        order = make_sale(self.seller, lines=[(self.cola, 1)])
        confirm_sales_order(order, self.admin)
        order.refresh_from_db()
        self.assertEqual((order.status, order.confirmed_by), (S.CONFIRMED, self.admin))

    def test_seller_cannot_cancel_confirmed_sale(self):
        order = make_sale(self.seller, lines=[(self.cola, 2)], confirm=True)
        with self.assertRaises(PermissionDenied):
            cancel_sales_order(order, self.seller)
        order.refresh_from_db()
        self.assertEqual(order.status, S.CONFIRMED)
        self.assertEqual(stock_of(self.cola), 8)


class CancelTests(SalesServiceTestCase):
    def test_cancel_confirmed_restores_stock_with_reversals(self):
        order = make_sale(self.seller, lines=[(self.cola, 3), (self.chips, 4)], confirm=True)
        cancel_sales_order(order, self.admin, reason="Customer returned goods")
        order.refresh_from_db()
        self.assertEqual(order.status, S.CANCELLED)
        self.assertEqual(order.cancelled_by, self.admin)
        self.assertIsNotNone(order.confirmed_at)  # history kept
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (10, 4))
        reversals = StockMovement.objects.filter(movement_type=REVERSAL)
        self.assertEqual(reversals.count(), 2)
        cola = reversals.get(product=self.cola)
        self.assertEqual((cola.quantity, cola.signed_quantity), (3, 3))
        self.assertEqual(cola.sales_order_item, order.items.get(product=self.cola))
        self.assertIn("Customer returned goods", cola.notes)
        self.assertEqual(self.sale_movements().filter(movement_type=SALE).count(), 2)  # kept

    def test_cancel_twice_restores_once(self):
        order = make_sale(self.seller, lines=[(self.cola, 3)], confirm=True)
        cancel_sales_order(order, self.admin)
        with self.assertRaises(ValidationError) as ctx:
            cancel_sales_order(order, self.admin)
        self.assertEqual(ctx.exception.error_list[0].code, "already_cancelled")
        self.assertEqual(stock_of(self.cola), 10)
        self.assertEqual(StockMovement.objects.filter(movement_type=REVERSAL).count(), 1)

    def test_cancelled_sale_cannot_be_confirmed(self):
        order = make_sale(self.seller, lines=[(self.cola, 3)], confirm=True)
        cancel_sales_order(order, self.admin)
        with self.assertRaises(ValidationError):
            confirm_sales_order(order, self.admin)
        self.assertEqual(stock_of(self.cola), 10)

    def test_cancel_restores_even_if_product_deactivated_later(self):
        order = make_sale(self.seller, lines=[(self.cola, 3)], confirm=True)
        self.cola.is_active = False
        self.cola.save()
        cancel_sales_order(order, self.admin)
        self.assertEqual(stock_of(self.cola), 10)

    def test_failed_cancellation_rolls_back(self):
        order = make_sale(self.seller, lines=[(self.cola, 3), (self.chips, 1)], confirm=True)
        with mock.patch.object(SalesOrder, "transition_to", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                cancel_sales_order(order, self.admin)
        order.refresh_from_db()
        self.assertEqual(order.status, S.CONFIRMED)
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (7, 3))
        self.assertFalse(StockMovement.objects.filter(movement_type=REVERSAL).exists())

    def test_purchase_receipts_unaffected(self):
        receipts = StockMovement.objects.filter(movement_type=StockMovement.Type.PURCHASE_RECEIPT)
        self.assertEqual(receipts.count(), 2)
        self.assertTrue(all(m.purchase_order_item_id and not m.sales_order_item_id for m in receipts))
