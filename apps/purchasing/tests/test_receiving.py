from decimal import Decimal
from unittest import mock

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.purchasing.models import PurchaseOrder
from apps.purchasing.services import receive_purchase_order

from .factories import make_order, make_product, make_supplier

S = PurchaseOrder.Status


class ReceivingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.supplier = make_supplier()
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.00"))
        cls.chips = make_product("CHIP-1", cost_price=Decimal("4.00"))

    def setUp(self):
        self.order = make_order(self.admin, supplier=self.supplier,
                                lines=[(self.cola, 10), (self.chips, 4)], submit=True)
        self.cola_line = self.order.items.get(product=self.cola)
        self.chips_line = self.order.items.get(product=self.chips)

    def receive(self, quantities, order=None, **kwargs):
        return receive_purchase_order(order or self.order, quantities, self.admin, **kwargs)

    def stock(self, product):
        balance = StockBalance.objects.filter(product=product).first()
        return balance.quantity if balance else 0

    def assert_nothing_received(self):
        self.order.refresh_from_db()
        self.cola_line.refresh_from_db()
        self.chips_line.refresh_from_db()
        self.assertEqual(self.order.status, S.SUBMITTED)
        self.assertEqual((self.cola_line.quantity_received, self.chips_line.quantity_received), (0, 0))
        self.assertEqual((self.stock(self.cola), self.stock(self.chips)), (0, 0))
        self.assertFalse(StockMovement.objects.exists())

    def test_draft_cannot_be_received(self):
        draft = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 1)])
        with self.assertRaises(ValidationError) as ctx:
            self.receive({draft.items.get().pk: 1}, order=draft)
        self.assertEqual(ctx.exception.error_list[0].code, "not_receivable")
        self.assertFalse(StockMovement.objects.exists())

    def test_partial_receipt(self):
        movements = self.receive({self.cola_line.pk: 4}, notes="DN-1")
        self.order.refresh_from_db()
        self.cola_line.refresh_from_db()
        self.assertEqual(self.order.status, S.PARTIALLY_RECEIVED)
        self.assertEqual(self.cola_line.quantity_received, 4)
        self.assertEqual(self.cola_line.quantity_remaining, 6)
        self.assertEqual(self.stock(self.cola), 4)
        self.assertEqual(self.stock(self.chips), 0)
        (movement,) = movements
        self.assertEqual(movement.movement_type, StockMovement.Type.PURCHASE_RECEIPT)
        self.assertEqual((movement.product, movement.quantity), (self.cola, 4))
        self.assertEqual(movement.purchase_order_item, self.cola_line)
        self.assertEqual(movement.created_by, self.admin)
        self.assertEqual(movement.notes, "DN-1")

    def test_complete_receipt_in_one_go(self):
        self.receive({self.cola_line.pk: 10, self.chips_line.pk: 4})
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, S.RECEIVED)
        self.assertEqual((self.stock(self.cola), self.stock(self.chips)), (10, 4))
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_multiple_receipts_accumulate_with_separate_movements(self):
        self.receive({self.cola_line.pk: 3})
        self.receive({self.cola_line.pk: 5, self.chips_line.pk: 1})
        self.receive({self.cola_line.pk: 2, self.chips_line.pk: 3})
        self.cola_line.refresh_from_db()
        self.chips_line.refresh_from_db()
        self.assertEqual((self.cola_line.quantity_received, self.chips_line.quantity_received), (10, 4))
        self.assertEqual((self.stock(self.cola), self.stock(self.chips)), (10, 4))
        cola_movements = StockMovement.objects.filter(purchase_order_item=self.cola_line)
        self.assertEqual(sorted(cola_movements.values_list("quantity", flat=True)), [2, 3, 5])
        self.assertEqual(StockMovement.objects.filter(purchase_order_item=self.chips_line).count(), 2)
        self.assertEqual(StockBalance.objects.count(), 2)  # one balance per product
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, S.RECEIVED)

    def test_stock_adds_to_existing_balance_across_orders(self):
        self.receive({self.cola_line.pk: 10})
        other = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 7)], submit=True)
        self.receive({other.items.get().pk: 7}, order=other)
        self.assertEqual(self.stock(self.cola), 17)
        self.assertEqual(StockBalance.objects.filter(product=self.cola).count(), 1)

    def test_over_receiving_rejected(self):
        with self.assertRaises(ValidationError) as ctx:
            self.receive({self.cola_line.pk: 11})
        self.assertEqual(ctx.exception.error_list[0].code, "over_receipt")
        self.assert_nothing_received()

    def test_over_receiving_after_partial_rejected(self):
        self.receive({self.cola_line.pk: 8})
        with self.assertRaises(ValidationError):
            self.receive({self.cola_line.pk: 3})
        self.cola_line.refresh_from_db()
        self.assertEqual(self.cola_line.quantity_received, 8)
        self.assertEqual(self.stock(self.cola), 8)

    def test_fully_received_line_rejects_more(self):
        self.receive({self.chips_line.pk: 4})
        with self.assertRaises(ValidationError) as ctx:
            self.receive({self.chips_line.pk: 1, self.cola_line.pk: 1})
        self.assertEqual(ctx.exception.error_list[0].code, "line_complete")
        self.assertEqual(self.stock(self.cola), 0)  # the valid line wasn't applied either

    def test_zero_quantities_rejected(self):
        for quantities in ({}, {self.cola_line.pk: 0}, {self.cola_line.pk: 0, self.chips_line.pk: 0}):
            with self.subTest(quantities=quantities):
                with self.assertRaises(ValidationError) as ctx:
                    self.receive(quantities)
                self.assertEqual(ctx.exception.error_list[0].code, "nothing_received")
        self.assert_nothing_received()

    def test_negative_and_non_integer_quantities_rejected(self):
        for bad in (-1, 1.5, "3", True):
            with self.subTest(qty=bad):
                with self.assertRaises(ValidationError):
                    self.receive({self.cola_line.pk: bad})
        self.assert_nothing_received()

    def test_item_from_another_order_rejected(self):
        other = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)], submit=True)
        with self.assertRaises(ValidationError):
            self.receive({other.items.get().pk: 1})
        self.assert_nothing_received()
        self.assertEqual(other.items.get().quantity_received, 0)

    def test_failure_mid_receipt_rolls_back_everything(self):
        # The second line's movement fails after the first line was fully applied.
        real_create = StockMovement.objects.create
        calls = []

        def failing_create(**kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("simulated failure")
            return real_create(**kwargs)

        with mock.patch.object(StockMovement.objects, "create", side_effect=failing_create):
            with self.assertRaises(RuntimeError):
                self.receive({self.cola_line.pk: 10, self.chips_line.pk: 4})
        self.assertEqual(len(calls), 2)
        self.assert_nothing_received()
        self.assertFalse(StockBalance.objects.exists())

    def test_failure_in_status_update_rolls_back_stock(self):
        with mock.patch.object(PurchaseOrder, "transition_to", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.receive({self.cola_line.pk: 2})
        self.assert_nothing_received()

    def test_received_quantities_cannot_be_rewritten_via_model_validation(self):
        self.receive({self.cola_line.pk: 2})
        self.cola_line.refresh_from_db()
        self.cola_line.quantity_received = 0
        with self.assertRaises(ValidationError):
            self.cola_line.full_clean()  # order no longer draft: lines are locked
