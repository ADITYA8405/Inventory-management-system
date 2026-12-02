"""
Concurrent receiving against real PostgreSQL row locks.

Each test holds a lock in the main thread, starts competing receipts in
worker threads (each with its own database connection), checks they are
blocked on the lock, then releases it and checks the outcome.
"""

import threading
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import TransactionTestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.products.models import Product
from apps.purchasing.models import PurchaseOrder
from apps.purchasing.services import receive_purchase_order

from .factories import make_order, make_product, make_supplier


class ConcurrentReceivingTests(TransactionTestCase):
    serialized_rollback = True  # keep the role groups for later test cases

    def setUp(self):
        self.admin = make_user("admin1", role=ADMINISTRATOR)
        self.supplier = make_supplier()
        self.cola = make_product("COLA-1", cost_price=Decimal("10.00"))

    def run_workers(self, jobs, hold_lock):
        """Start one thread per (order, quantities) job while `hold_lock()` holds a row lock."""
        results = []
        lock = threading.Lock()

        def worker(order, quantities):
            try:
                receive_purchase_order(order, quantities, self.admin)
                outcome = "ok"
            except ValidationError as error:
                outcome = error.error_list[0].code
            finally:
                connection.close()
            with lock:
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

    def test_duplicate_receipt_of_same_order_applies_once(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 10)], submit=True)
        line = order.items.get()
        results = self.run_workers(
            [(order, {line.pk: 10}), (order, {line.pk: 10})],
            hold_lock=lambda: PurchaseOrder.objects.select_for_update().get(pk=order.pk),
        )
        # The second request sees the first one's receipt: nothing left to receive.
        self.assertEqual(results, ["not_receivable", "ok"])
        line.refresh_from_db()
        self.assertEqual(line.quantity_received, 10)
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 10)
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_competing_partial_receipts_cannot_over_receive(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 10)], submit=True)
        line = order.items.get()
        results = self.run_workers(
            [(order, {line.pk: 7}), (order, {line.pk: 7})],
            hold_lock=lambda: PurchaseOrder.objects.select_for_update().get(pk=order.pk),
        )
        self.assertEqual(results, ["ok", "over_receipt"])
        line.refresh_from_db()
        self.assertEqual(line.quantity_received, 7)
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 7)
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_simultaneous_first_receipts_create_one_balance(self):
        # Two different orders for the same product, no StockBalance yet.
        first = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 3)], submit=True)
        second = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 4)], submit=True)
        self.assertFalse(StockBalance.objects.exists())
        results = self.run_workers(
            [(first, {first.items.get().pk: 3}), (second, {second.items.get().pk: 4})],
            hold_lock=lambda: Product.objects.select_for_update(no_key=True).get(pk=self.cola.pk),
        )
        self.assertEqual(results, ["ok", "ok"])
        self.assertEqual(StockBalance.objects.filter(product=self.cola).count(), 1)
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 7)
        self.assertEqual(StockMovement.objects.count(), 2)
