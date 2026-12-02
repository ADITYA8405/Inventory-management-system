from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.purchasing.models import PurchaseOrder, PurchaseOrderItem

from .factories import make_order, make_product, make_supplier


class ModelTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.supplier = make_supplier()
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.50"))
        cls.chips = make_product("CHIP-1", cost_price=Decimal("4.25"))


class PurchaseOrderModelTests(ModelTestCase):
    def test_valid_order_defaults(self):
        order = PurchaseOrder(supplier=self.supplier, created_by=self.admin)
        order.full_clean()
        order.save()
        self.assertEqual(order.status, PurchaseOrder.Status.DRAFT)
        self.assertIsNotNone(order.order_date)
        self.assertIsNone(order.expected_date)
        self.assertEqual(order.number, f"PO-{order.pk:05d}")
        self.assertEqual(order.total, Decimal("0.00"))

    def test_inactive_supplier_rejected_for_new_order(self):
        order = PurchaseOrder(supplier=make_supplier("Gone", is_active=False), created_by=self.admin)
        with self.assertRaises(ValidationError) as ctx:
            order.full_clean()
        self.assertIn("supplier", ctx.exception.message_dict)

    def test_expected_date_not_before_order_date(self):
        order = PurchaseOrder(supplier=self.supplier, created_by=self.admin,
                              order_date="2026-11-10", expected_date="2026-11-01")
        with self.assertRaises(ValidationError):
            order.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            order.save()

    def test_supplier_and_user_are_protected(self):
        make_order(self.admin, supplier=self.supplier)
        with self.assertRaises(ProtectedError):
            self.supplier.delete()
        with self.assertRaises(ProtectedError):
            self.admin.delete()

    def test_invalid_status_rejected_by_database(self):
        order = make_order(self.admin)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PurchaseOrder.objects.filter(pk=order.pk).update(status="cancelled")

    def test_total_uses_decimal_arithmetic(self):
        order = make_order(self.admin, lines=[(self.cola, 3, "0.10"), (self.chips, 7, "0.20")])
        self.assertEqual(order.total, Decimal("1.70"))  # float would give 1.7000000000000002
        self.assertIsInstance(order.total, Decimal)

    def test_deleting_draft_cascades_to_items(self):
        order = make_order(self.admin, lines=[(self.cola, 1)])
        order.delete()
        self.assertFalse(PurchaseOrderItem.objects.exists())


class PurchaseOrderItemModelTests(ModelTestCase):
    def setUp(self):
        self.order = make_order(self.admin, supplier=self.supplier)

    def item(self, **overrides):
        data = {"purchase_order": self.order, "product": self.cola, "quantity_ordered": 5,
                "unit_cost": Decimal("10.50")}
        data.update(overrides)
        return PurchaseOrderItem(**data)

    def test_valid_item_and_calculations(self):
        item = self.item(quantity_ordered=4, unit_cost=Decimal("12.345").quantize(Decimal("0.01")))
        item.full_clean()
        item.save()
        self.assertEqual(item.quantity_received, 0)
        self.assertEqual(item.quantity_remaining, 4)
        self.assertEqual(item.line_total, Decimal("49.36"))
        self.assertFalse(item.is_fully_received)

    def test_quantity_ordered_must_be_positive(self):
        with self.assertRaises(ValidationError):
            self.item(quantity_ordered=0).full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.item(quantity_ordered=0).save()

    def test_received_cannot_exceed_ordered(self):
        with self.assertRaises(ValidationError):
            self.item(quantity_ordered=2, quantity_received=3).full_clean()
        item = self.item(quantity_ordered=2)
        item.save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            PurchaseOrderItem.objects.filter(pk=item.pk).update(quantity_received=3)

    def test_received_cannot_be_negative_in_database(self):
        item = self.item()
        item.save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            PurchaseOrderItem.objects.filter(pk=item.pk).update(quantity_received=-1)

    def test_negative_unit_cost_rejected(self):
        with self.assertRaises(ValidationError):
            self.item(unit_cost=Decimal("-0.01")).full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.item(unit_cost=Decimal("-0.01")).save()

    def test_zero_unit_cost_allowed(self):
        self.item(unit_cost=Decimal("0.00")).full_clean()

    def test_duplicate_product_rejected(self):
        self.item().save()
        with self.assertRaises(ValidationError):
            self.item().full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.item().save()

    def test_same_product_allowed_on_different_orders(self):
        self.item().save()
        other = make_order(self.admin, supplier=self.supplier)
        self.item(purchase_order=other).full_clean()

    def test_inactive_product_cannot_be_added(self):
        retired = make_product("OLD-1", is_active=False)
        with self.assertRaises(ValidationError) as ctx:
            self.item(product=retired).full_clean()
        self.assertIn("product", ctx.exception.message_dict)

    def test_product_is_protected(self):
        self.item().save()
        with self.assertRaises(ProtectedError):
            self.cola.delete()

    def test_unit_cost_snapshot_unchanged_when_product_cost_changes(self):
        order = make_order(self.admin, lines=[(self.cola, 2)], submit=True)
        item = order.items.get()
        self.assertEqual(item.unit_cost, Decimal("10.50"))
        self.cola.cost_price = Decimal("99.99")
        self.cola.save()
        item.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(item.unit_cost, Decimal("10.50"))
        self.assertEqual(order.total, Decimal("21.00"))

    def test_lines_locked_after_submission(self):
        order = make_order(self.admin, lines=[(self.cola, 2)], submit=True)
        item = order.items.get()
        item.quantity_ordered = 50
        with self.assertRaises(ValidationError):
            item.full_clean()
