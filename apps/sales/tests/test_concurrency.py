"""
Concurrent confirmation/cancellation against real PostgreSQL row locks.

Each test holds a row lock in the main thread, starts competing requests in
worker threads (each with its own database connection), checks they are
blocked on that lock, then releases it and checks the outcome.
"""

import threading
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import TransactionTestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockMovement
from apps.products.models import Product
from apps.sales.models import SalesOrder
from apps.sales.services import cancel_sales_order, confirm_sales_order

from .factories import add_stock, make_product, make_sale, stock_of


class ConcurrentSalesTests(TransactionTestCase):
    serialized_rollback = True  # keep the role groups for later test cases

    def setUp(self):
        self.admin = make_user("admin1", role=ADMINISTRATOR)
        self.seller = make_user("seller1", role=SALES_EMPLOYEE)
        self.cola = make_product("COLA-1", selling_price=Decimal("20.00"))
        add_stock(self.cola, 10, self.admin)

    def run_workers(self, jobs, hold_lock):
        """jobs: (function, order, user). Runs them while hold_lock() holds a row lock."""
        results = []
        guard = threading.Lock()

        def worker(func, order, user):
            try:
                func(order, user)
                outcome = "ok"
            except ValidationError as error:
                outcome = error.error_list[0].code
            finally:
                connection.close()
            with guard:
                results.append(outcome)

        threads = [threading.Thread(target=worker, args=job) for job in jobs]
        with transaction.atomic():
            hold_lock()
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=0.5)
            self.assertTrue(all(t.is_alive() for t in threads), "workers should wait for the lock")
        for t in threads:
            t.join(timeout=15)
        self.assertFalse(any(t.is_alive() for t in threads))
        return sorted(results)

    def lock_product(self):
        Product.objects.select_for_update(no_key=True).get(pk=self.cola.pk)

    def test_two_orders_cannot_sell_the_same_stock(self):
        first = make_sale(self.seller, lines=[(self.cola, 7)])
        second = make_sale(self.admin, lines=[(self.cola, 7)])
        results = self.run_workers(
            [(confirm_sales_order, first, self.seller), (confirm_sales_order, second, self.admin)],
            hold_lock=self.lock_product,
        )
        self.assertEqual(results, ["insufficient_stock", "ok"])
        self.assertEqual(stock_of(self.cola), 3)  # never negative
        self.assertEqual(StockMovement.objects.filter(movement_type="sale").count(), 1)
        statuses = sorted(SalesOrder.objects.values_list("status", flat=True))
        self.assertEqual(statuses, ["confirmed", "draft"])

    def test_many_orders_never_oversell(self):
        orders = [make_sale(self.seller, lines=[(self.cola, 3)]) for _ in range(5)]
        results = self.run_workers([(confirm_sales_order, o, self.seller) for o in orders],
                                   hold_lock=self.lock_product)
        self.assertEqual(results.count("ok"), 3)  # 3 × 3 = 9 of 10
        self.assertEqual(results.count("insufficient_stock"), 2)
        self.assertEqual(stock_of(self.cola), 1)
        self.assertEqual(StockMovement.objects.filter(movement_type="sale").count(), 3)

    def test_duplicate_confirmation_deducts_once(self):
        order = make_sale(self.seller, lines=[(self.cola, 4)])
        results = self.run_workers(
            [(confirm_sales_order, order, self.seller), (confirm_sales_order, order, self.seller)],
            hold_lock=lambda: SalesOrder.objects.select_for_update().get(pk=order.pk),
        )
        self.assertEqual(results, ["not_draft", "ok"])
        self.assertEqual(stock_of(self.cola), 6)
        self.assertEqual(StockMovement.objects.filter(movement_type="sale").count(), 1)

    def test_duplicate_cancellation_restores_once(self):
        order = make_sale(self.seller, lines=[(self.cola, 4)], confirm=True)
        self.assertEqual(stock_of(self.cola), 6)
        results = self.run_workers(
            [(cancel_sales_order, order, self.admin), (cancel_sales_order, order, self.admin)],
            hold_lock=lambda: SalesOrder.objects.select_for_update().get(pk=order.pk),
        )
        self.assertEqual(results, ["already_cancelled", "ok"])
        self.assertEqual(stock_of(self.cola), 10)
        self.assertEqual(StockMovement.objects.filter(movement_type="sale_cancellation").count(), 1)
