from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.inventory.services import stock_in
from apps.purchasing.tests.factories import make_order, make_product, make_supplier


class StockInTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.00"))
        order = make_order(cls.admin, supplier=make_supplier(), lines=[(cls.cola, 50)], submit=True)
        cls.line = order.items.get()

    def stock_in(self, quantity, **kwargs):
        kwargs.setdefault("purchase_order_item", self.line)
        with transaction.atomic():
            return stock_in(product=self.cola, quantity=quantity,
                            movement_type=StockMovement.Type.PURCHASE_RECEIPT,
                            created_by=self.admin, **kwargs)

    def test_creates_balance_then_increments(self):
        self.stock_in(3)
        self.stock_in(4)
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 7)
        self.assertEqual(StockBalance.objects.count(), 1)
        self.assertEqual(sorted(StockMovement.objects.values_list("quantity", flat=True)), [3, 4])

    def test_rejects_non_positive_quantities(self):
        for bad in (0, -1, 1.0):
            with self.subTest(qty=bad), self.assertRaises(ValueError):
                self.stock_in(bad)
        self.assertFalse(StockMovement.objects.exists())

    def test_requires_transaction(self):
        with self.assertRaises(RuntimeError):
            # TestCase wraps tests in a transaction, so fake the "outside" state.
            from unittest import mock
            from django.db import connection
            with mock.patch.object(connection, "in_atomic_block", False):
                stock_in(product=self.cola, quantity=1,
                         movement_type=StockMovement.Type.PURCHASE_RECEIPT, created_by=self.admin)

    def test_database_constraints(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockMovement.objects.create(product=self.cola, movement_type="purchase_receipt",
                                         quantity=0, purchase_order_item=self.line,
                                         created_by=self.admin)
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockMovement.objects.create(product=self.cola, movement_type="purchase_receipt",
                                         quantity=1, created_by=self.admin)  # receipt w/o line
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockMovement.objects.create(product=self.cola, movement_type="adjustment",
                                         quantity=1, purchase_order_item=self.line,
                                         created_by=self.admin)
        StockBalance.objects.create(product=self.cola)
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockBalance.objects.create(product=self.cola)  # one balance per product
        with self.assertRaises(IntegrityError), transaction.atomic():
            StockBalance.objects.filter(product=self.cola).update(quantity=-1)

    def test_history_is_protected(self):
        self.stock_in(2)
        with self.assertRaises(ProtectedError):
            self.line.delete()
        with self.assertRaises(ProtectedError):
            self.cola.delete()


class SalesMovementFoundationTests(TestCase):
    """Phase 7 additions: stock_out(), sales movement types and their constraints."""

    @classmethod
    def setUpTestData(cls):
        from apps.sales.tests.factories import add_stock, make_sale

        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.00"))
        add_stock(cls.cola, 5, cls.admin)
        cls.sale_line = make_sale(cls.admin, lines=[(cls.cola, 2)]).items.get()
        cls.purchase_line = cls.cola.purchase_order_items.get()

    def test_direction_is_enforced_by_type(self):
        from apps.inventory.services import stock_out

        with transaction.atomic(), self.assertRaises(ValueError):
            stock_in(product=self.cola, quantity=1, movement_type=StockMovement.Type.SALE,
                     created_by=self.admin, sales_order_item=self.sale_line)
        with transaction.atomic(), self.assertRaises(ValueError):
            stock_out(product=self.cola, quantity=1, movement_type=StockMovement.Type.SALE_CANCELLATION,
                      created_by=self.admin, sales_order_item=self.sale_line)

    def test_stock_out_refuses_to_go_negative(self):
        from apps.inventory.services import InsufficientStock, stock_out

        with transaction.atomic(), self.assertRaises(InsufficientStock) as ctx:
            stock_out(product=self.cola, quantity=6, movement_type=StockMovement.Type.SALE,
                      created_by=self.admin, sales_order_item=self.sale_line)
        self.assertEqual((ctx.exception.available, ctx.exception.requested), (5, 6))
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 5)

    def test_sales_movement_constraints(self):
        def create(**kwargs):
            data = {"product": self.cola, "quantity": 1, "created_by": self.admin}
            data.update(kwargs)
            return StockMovement.objects.create(**data)

        with self.assertRaises(IntegrityError), transaction.atomic():
            create(movement_type="sale")  # no sales line
        with self.assertRaises(IntegrityError), transaction.atomic():
            create(movement_type="sale_cancellation")
        with self.assertRaises(IntegrityError), transaction.atomic():
            create(movement_type="sale", sales_order_item=self.sale_line,
                   purchase_order_item=self.purchase_line)  # two sources
        create(movement_type="sale", sales_order_item=self.sale_line)
        with self.assertRaises(IntegrityError), transaction.atomic():
            create(movement_type="sale", sales_order_item=self.sale_line)  # second sale for line
        create(movement_type="sale_cancellation", sales_order_item=self.sale_line)
        with self.assertRaises(IntegrityError), transaction.atomic():
            create(movement_type="sale_cancellation", sales_order_item=self.sale_line)

    def test_signed_quantity(self):
        receipt = StockMovement.objects.get(movement_type="purchase_receipt")
        self.assertEqual(receipt.signed_quantity, 5)
        self.assertTrue(str(receipt).endswith("+5"))
