"""adjust_stock(): Administrator stock adjustments, and the derived stock status."""

from unittest import mock

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.inventory.services import (
    MAX_STOCK_QUANTITY,
    Adjustment,
    InsufficientStock,
    StockStatus,
    adjust_stock,
    with_stock_status,
)
from apps.products.models import Product
from apps.sales.tests.factories import add_stock, make_product, make_sale, stock_of

T = StockMovement.Type


class AdjustmentTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.cola = make_product("COLA-1", name="Cola")
        add_stock(cls.cola, 10, cls.admin)
        cls.chips = make_product("CHIP-1", name="Chips")  # never received: no balance row

    def adjust(self, direction, quantity, product=None, user=None, reason="Stock count", **kwargs):
        return adjust_stock(product=product or self.cola, direction=direction, quantity=quantity,
                            reason=reason, user=user or self.admin, **kwargs)

    def assertUnchanged(self, cola=10, movements=1):
        self.assertEqual(stock_of(self.cola), cola)
        self.assertEqual(stock_of(self.chips), 0)
        self.assertEqual(StockMovement.objects.count(), movements)


class SuccessfulAdjustmentTests(AdjustmentTestCase):
    def test_increase(self):
        result = self.adjust(Adjustment.INCREASE, 5, reason="  Found in back room  ")
        self.assertEqual((result.quantity_before, result.quantity_after), (10, 15))
        self.assertEqual(stock_of(self.cola), 15)
        movement = StockMovement.objects.get(pk=result.movement.pk)
        self.assertEqual(movement.movement_type, T.ADJUSTMENT_IN)
        self.assertEqual(movement.quantity, 5)  # positive-quantity convention
        self.assertEqual(movement.signed_quantity, 5)
        self.assertTrue(movement.is_inbound and movement.is_adjustment)
        self.assertEqual(movement.notes, "Found in back room")  # reason, stripped
        self.assertEqual(movement.created_by, self.admin)
        self.assertIsNone(movement.purchase_order_item)
        self.assertIsNone(movement.sales_order_item)
        self.assertIsNone(movement.source_order)

    def test_decrease(self):
        result = self.adjust(Adjustment.DECREASE, 4, reason="Damaged")
        self.assertEqual((result.quantity_before, result.quantity_after), (10, 6))
        self.assertEqual(stock_of(self.cola), 6)
        movement = result.movement
        self.assertEqual((movement.movement_type, movement.quantity, movement.signed_quantity),
                         (T.ADJUSTMENT_OUT, 4, -4))
        self.assertFalse(movement.is_inbound)
        self.assertEqual((movement.notes, movement.created_by), ("Damaged", self.admin))

    def test_decrease_to_exactly_zero(self):
        self.adjust(Adjustment.DECREASE, 10)
        self.assertEqual(stock_of(self.cola), 0)

    def test_increase_creates_balance_for_product_without_one(self):
        self.assertFalse(StockBalance.objects.filter(product=self.chips).exists())
        result = self.adjust(Adjustment.INCREASE, 3, product=self.chips)
        self.assertEqual((result.quantity_before, result.quantity_after), (0, 3))
        self.assertEqual(StockBalance.objects.get(product=self.chips).quantity, 3)

    def test_matching_expected_quantity_is_accepted(self):
        self.adjust(Adjustment.INCREASE, 1, expected_quantity=10)
        self.assertEqual(stock_of(self.cola), 11)

    def test_superuser_may_adjust(self):
        root = make_user("root", is_superuser=True)
        self.adjust(Adjustment.INCREASE, 1, user=root)
        self.assertEqual(stock_of(self.cola), 11)

    def test_adjustments_on_ledger_alongside_order_movements(self):
        self.adjust(Adjustment.DECREASE, 2)
        make_sale(self.admin, lines=[(self.cola, 3)], confirm=True)
        self.adjust(Adjustment.INCREASE, 1)
        types = list(StockMovement.objects.filter(product=self.cola)
                     .order_by("pk").values_list("movement_type", flat=True))
        self.assertEqual(types, [T.PURCHASE_RECEIPT, T.ADJUSTMENT_OUT, T.SALE, T.ADJUSTMENT_IN])
        total = sum(m.signed_quantity for m in StockMovement.objects.filter(product=self.cola))
        self.assertEqual(total, stock_of(self.cola))  # ledger reconciles with the balance
        self.assertEqual(stock_of(self.cola), 6)


class RejectedAdjustmentTests(AdjustmentTestCase):
    def assertRejected(self, code, *args, **kwargs):
        with self.assertRaises(ValidationError) as ctx:
            self.adjust(*args, **kwargs)
        self.assertEqual(ctx.exception.error_list[0].code, code)
        self.assertUnchanged()

    def test_reason_is_mandatory(self):
        for reason in ("", "   \n ", None):
            with self.subTest(reason=reason):
                self.assertRejected("reason_required", Adjustment.INCREASE, 1, reason=reason)

    def test_zero_negative_and_non_integer_quantities(self):
        for quantity in (0, -1, -50, 1.5, 2.0, "3", True, None):
            for direction in Adjustment.values:
                with self.subTest(quantity=quantity, direction=direction):
                    self.assertRejected("invalid_quantity", direction, quantity)

    def test_invalid_direction(self):
        for direction in ("", "sideways", T.SALE, None):
            with self.subTest(direction=direction):
                self.assertRejected("invalid_direction", direction, 1)

    def test_decrease_below_zero(self):
        with self.assertRaises(InsufficientStock) as ctx:
            self.adjust(Adjustment.DECREASE, 11)
        self.assertEqual((ctx.exception.available, ctx.exception.requested), (10, 11))
        self.assertEqual(ctx.exception.code, "insufficient_stock")
        self.assertUnchanged()

    def test_decrease_product_without_balance(self):
        with self.assertRaises(InsufficientStock):
            self.adjust(Adjustment.DECREASE, 1, product=self.chips)
        self.assertFalse(StockBalance.objects.filter(product=self.chips).exists())
        self.assertUnchanged()

    def test_stale_expected_quantity(self):
        self.assertRejected("stock_changed", Adjustment.DECREASE, 1, expected_quantity=12)

    def test_increase_beyond_column_limit(self):
        self.assertRejected("quantity_too_large", Adjustment.INCREASE, MAX_STOCK_QUANTITY)

    def test_only_administrators(self):
        inactive_admin = make_user("admin2", role=ADMINISTRATOR, is_active=False)
        for user in (self.seller, make_user("norole"), inactive_admin):
            for direction in Adjustment.values:
                with self.subTest(user=user.username, direction=direction), \
                        self.assertRaises(PermissionDenied):
                    self.adjust(direction, 1, user=user)
        self.assertUnchanged()


class AdjustmentRollbackTests(AdjustmentTestCase):
    def test_failed_movement_rolls_back_balance(self):
        for direction in Adjustment.values:
            with self.subTest(direction=direction):
                with mock.patch("apps.inventory.services._record",
                                side_effect=IntegrityError("simulated failure")), \
                        self.assertRaises(IntegrityError):
                    self.adjust(direction, 3)
                self.assertUnchanged()

    def test_failed_first_increase_leaves_no_balance_row(self):
        with mock.patch("apps.inventory.services._record", side_effect=RuntimeError("boom")), \
                self.assertRaises(RuntimeError):
            self.adjust(Adjustment.INCREASE, 3, product=self.chips)
        self.assertFalse(StockBalance.objects.filter(product=self.chips).exists())
        self.assertUnchanged()

    def test_error_in_enclosing_transaction_rolls_back_adjustment(self):
        with self.assertRaises(RuntimeError), transaction.atomic():
            self.adjust(Adjustment.INCREASE, 5)
            self.assertEqual(stock_of(self.cola), 15)
            raise RuntimeError("caller failed afterwards")
        self.assertUnchanged()


class AdjustmentConstraintTests(AdjustmentTestCase):
    """Database backstops: adjustments always have a reason and no order line."""

    def create(self, **kwargs):
        data = {"product": self.cola, "quantity": 1, "created_by": self.admin, "notes": "Reason"}
        data.update(kwargs)
        return StockMovement.objects.create(**data)

    def test_adjustment_requires_reason(self):
        for movement_type in (T.ADJUSTMENT_IN, T.ADJUSTMENT_OUT):
            with self.subTest(movement_type=movement_type), self.assertRaises(IntegrityError), \
                    transaction.atomic():
                self.create(movement_type=movement_type, notes="")

    def test_adjustment_has_no_order_line(self):
        purchase_line = self.cola.purchase_order_items.get()
        sale_line = make_sale(self.admin, lines=[(self.cola, 1)]).items.get()
        for link in ({"purchase_order_item": purchase_line}, {"sales_order_item": sale_line}):
            with self.subTest(link=link), self.assertRaises(IntegrityError), transaction.atomic():
                self.create(movement_type=T.ADJUSTMENT_IN, **link)

    def test_valid_adjustment_rows(self):
        self.create(movement_type=T.ADJUSTMENT_IN)
        self.create(movement_type=T.ADJUSTMENT_OUT)

    def test_unknown_types_still_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.create(movement_type="adjustment")


class StockStatusTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)

    def status_of(self, product):
        return with_stock_status(Product.objects.filter(pk=product.pk)).get().stock_status

    def test_classification(self):
        cases = [  # (stock, threshold, expected)
            (None, 10, StockStatus.OUT_OF_STOCK),  # no balance row at all
            (0, 10, StockStatus.OUT_OF_STOCK),     # balance row at zero
            (1, 10, StockStatus.LOW_STOCK),
            (10, 10, StockStatus.LOW_STOCK),       # at the threshold is low
            (11, 10, StockStatus.IN_STOCK),
            (0, 0, StockStatus.OUT_OF_STOCK),
            (1, 0, StockStatus.IN_STOCK),          # threshold 0: never "low"
        ]
        for i, (stock, threshold, expected) in enumerate(cases):
            with self.subTest(stock=stock, threshold=threshold):
                product = make_product(f"P-{i}", low_stock_threshold=threshold)
                if stock is not None:
                    StockBalance.objects.create(product=product, quantity=stock)
                self.assertEqual(self.status_of(product), expected)

    def test_status_follows_threshold_changes(self):
        product = make_product("P-1", low_stock_threshold=5)
        StockBalance.objects.create(product=product, quantity=5)
        self.assertEqual(self.status_of(product), StockStatus.LOW_STOCK)
        Product.objects.filter(pk=product.pk).update(low_stock_threshold=4)
        self.assertEqual(self.status_of(product), StockStatus.IN_STOCK)
