"""inventory.0003 (sales movements) must apply cleanly over existing purchase receipts."""

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.sales.tests.factories import add_stock, make_product

BEFORE = [("inventory", "0002_initial")]
AFTER = [("inventory", "0003_stockmovement_sales_movements")]


class SalesMovementsMigrationTests(TransactionTestCase):
    serialized_rollback = True

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)

    def migrate_to_latest(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_purchase_receipts_survive_migration(self):
        admin = make_user("admin1", role=ADMINISTRATOR)
        cola = make_product("COLA-1")
        add_stock(cola, 12, admin)
        receipt_id = StockMovement.objects.get().pk

        try:
            self.migrate(BEFORE)  # back to the Phase 6 schema; the receipt stays
            with connection.cursor() as cursor:
                cursor.execute("SELECT movement_type, quantity FROM inventory_stockmovement")
                self.assertEqual(cursor.fetchall(), [("purchase_receipt", 12)])
            self.migrate(AFTER)  # re-adds the column and validates every new constraint
        finally:
            self.migrate_to_latest()  # later migrations (e.g. 0004) must be back for other tests

        receipt = StockMovement.objects.get(pk=receipt_id)
        self.assertEqual((receipt.movement_type, receipt.quantity), ("purchase_receipt", 12))
        self.assertIsNotNone(receipt.purchase_order_item_id)
        self.assertIsNone(receipt.sales_order_item_id)
        self.assertEqual(StockBalance.objects.get(product=cola).quantity, 12)


class StockAdjustmentsMigrationTests(TransactionTestCase):
    """inventory.0004 (adjustments) must apply cleanly over receipts and sales movements."""

    serialized_rollback = True

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)

    def test_existing_movements_survive_migration(self):
        from apps.sales.tests.factories import make_sale

        admin = make_user("admin1", role=ADMINISTRATOR)
        cola = make_product("COLA-1")
        add_stock(cola, 12, admin)
        make_sale(admin, lines=[(cola, 5)], confirm=True)
        before = list(StockMovement.objects.order_by("pk").values_list("movement_type", "quantity"))

        try:
            self.migrate([("inventory", "0003_stockmovement_sales_movements")])
            self.migrate([("inventory", "0004_stock_adjustments")])  # validates the new constraints
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

        after = list(StockMovement.objects.order_by("pk").values_list("movement_type", "quantity"))
        self.assertEqual(after, before)
        self.assertEqual(after, [("purchase_receipt", 12), ("sale", 5)])
        self.assertEqual(StockBalance.objects.get(product=cola).quantity, 7)
