"""
Concurrent stock adjustments against real PostgreSQL row locks.

As in apps/sales/tests/test_concurrency.py: the main thread holds the
product row lock, competing operations start in worker threads (each with
its own database connection), the test checks they are blocked on the
lock, then releases it and checks the outcome.
"""

import threading
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import TransactionTestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockMovement
from apps.inventory.services import Adjustment, adjust_stock
from apps.products.models import Product
from apps.sales.services import confirm_sales_order
from apps.sales.tests.factories import add_stock, make_product, make_sale, stock_of


class ConcurrentAdjustmentTests(TransactionTestCase):
    serialized_rollback = True  # keep the role groups for later test cases

    def setUp(self):
        self.admin = make_user("admin1", role=ADMINISTRATOR)
        self.admin2 = make_user("admin2", role=ADMINISTRATOR)
        self.seller = make_user("seller1", role=SALES_EMPLOYEE)
        self.cola = make_product("COLA-1", selling_price=Decimal("20.00"))
        add_stock(self.cola, 10, self.admin)

    def adjustment(self, direction, quantity, user=None, **kwargs):
        def run():
            adjust_stock(product=self.cola, direction=direction, quantity=quantity,
                         reason="Concurrent test", user=user or self.admin, **kwargs)
        return run

    def run_workers(self, jobs):
        """jobs: callables. Runs them while this thread holds the product row lock."""
        results = []
        guard = threading.Lock()

        def worker(job):
            try:
                job()
                outcome = "ok"
            except ValidationError as error:
                outcome = error.error_list[0].code
            finally:
                connection.close()
            with guard:
                results.append(outcome)

        threads = [threading.Thread(target=worker, args=(job,)) for job in jobs]
        with transaction.atomic():
            Product.objects.select_for_update(no_key=True).get(pk=self.cola.pk)
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=0.5)
            self.assertTrue(all(t.is_alive() for t in threads), "workers should wait for the lock")
        for t in threads:
            t.join(timeout=15)
        self.assertFalse(any(t.is_alive() for t in threads))
        return sorted(results)

    def adjustments(self):
        return StockMovement.objects.filter(movement_type__startswith="adjustment")

    def test_two_decreases_cannot_take_the_same_stock(self):
        results = self.run_workers([self.adjustment(Adjustment.DECREASE, 7),
                                    self.adjustment(Adjustment.DECREASE, 7, user=self.admin2)])
        self.assertEqual(results, ["insufficient_stock", "ok"])
        self.assertEqual(stock_of(self.cola), 3)  # never negative
        self.assertEqual(self.adjustments().count(), 1)

    def test_many_decreases_never_go_negative(self):
        results = self.run_workers([self.adjustment(Adjustment.DECREASE, 3) for _ in range(5)])
        self.assertEqual(results.count("ok"), 3)  # 3 x 3 = 9 of 10
        self.assertEqual(results.count("insufficient_stock"), 2)
        self.assertEqual(stock_of(self.cola), 1)
        self.assertEqual(self.adjustments().count(), 3)

    def test_increase_and_decrease_both_apply_without_lost_updates(self):
        results = self.run_workers([self.adjustment(Adjustment.INCREASE, 5),
                                    self.adjustment(Adjustment.DECREASE, 8, user=self.admin2)])
        self.assertEqual(results, ["ok", "ok"])
        self.assertEqual(stock_of(self.cola), 7)  # 10 + 5 - 8
        ledger = sum(m.signed_quantity for m in StockMovement.objects.filter(product=self.cola))
        self.assertEqual(ledger, 7)
        self.assertEqual(set(self.adjustments().values_list("created_by__username", flat=True)),
                         {"admin1", "admin2"})

    def test_adjustment_competes_safely_with_a_sale(self):
        sale = make_sale(self.seller, lines=[(self.cola, 6)])
        results = self.run_workers([self.adjustment(Adjustment.DECREASE, 6),
                                    lambda: confirm_sales_order(sale, self.seller)])
        self.assertEqual(results, ["insufficient_stock", "ok"])
        self.assertEqual(stock_of(self.cola), 4)

    def test_two_admins_reviewing_the_same_figure(self):
        # Both saw 10 on the form; the second must re-review instead of
        # applying a change based on a stale number.
        results = self.run_workers([
            self.adjustment(Adjustment.DECREASE, 2, expected_quantity=10),
            self.adjustment(Adjustment.INCREASE, 4, user=self.admin2, expected_quantity=10),
        ])
        self.assertEqual(results, ["ok", "stock_changed"])
        self.assertIn(stock_of(self.cola), (8, 14))
        self.assertEqual(self.adjustments().count(), 1)
