from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase
from django.utils import timezone

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.sales.models import SalesOrder, SalesOrderItem

from .factories import add_stock, make_customer, make_product, make_sale


class SalesModelTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.other_seller = make_user("seller2", role=SALES_EMPLOYEE)
        cls.customer = make_customer()
        cls.cola = make_product("COLA-1", selling_price=Decimal("20.00"))
        cls.chips = make_product("CHIP-1", selling_price=Decimal("0.10"))


class SalesOrderModelTests(SalesModelTestCase):
    def test_defaults_and_walk_in(self):
        order = SalesOrder(created_by=self.seller)
        order.full_clean()  # customer is optional
        order.save()
        self.assertEqual(order.status, SalesOrder.Status.DRAFT)
        self.assertIsNone(order.customer)
        self.assertEqual(order.customer_name, "Walk-in customer")
        self.assertEqual(order.number, f"SO-{order.pk:05d}")
        self.assertIsNotNone(order.order_date)
        self.assertEqual(order.total, Decimal("0.00"))

    def test_customer_order(self):
        order = make_sale(self.seller, customer=self.customer)
        self.assertEqual(order.customer_name, "Asha Patel")

    def test_inactive_customer_rejected_for_new_order(self):
        order = SalesOrder(created_by=self.seller, customer=make_customer("Gone", is_active=False))
        with self.assertRaises(ValidationError) as ctx:
            order.full_clean()
        self.assertIn("customer", ctx.exception.message_dict)

    def test_protected_references(self):
        make_sale(self.seller, customer=self.customer, lines=[(self.cola, 1)])
        for obj in (self.customer, self.seller, self.cola):
            with self.subTest(obj=obj), self.assertRaises(ProtectedError):
                obj.delete()

    def test_status_constraints_in_database(self):
        order = make_sale(self.seller)
        with self.assertRaises(IntegrityError), transaction.atomic():
            SalesOrder.objects.filter(pk=order.pk).update(status="shipped")
        # Confirmed without a confirmation timestamp is impossible.
        with self.assertRaises(IntegrityError), transaction.atomic():
            SalesOrder.objects.filter(pk=order.pk).update(status="confirmed")
        with self.assertRaises(IntegrityError), transaction.atomic():
            SalesOrder.objects.filter(pk=order.pk).update(status="cancelled")
        SalesOrder.objects.filter(pk=order.pk).update(status="cancelled", cancelled_at=timezone.now())

    def test_transition_table(self):
        S = SalesOrder.Status
        order = SalesOrder(status=S.DRAFT)
        self.assertTrue(order.can_transition_to(S.CONFIRMED))
        self.assertTrue(order.can_transition_to(S.CANCELLED))
        self.assertFalse(order.can_transition_to(S.DRAFT))
        order.status = S.CONFIRMED
        self.assertEqual({s for s in S.values if order.can_transition_to(s)}, {S.CANCELLED})
        order.status = S.CANCELLED
        self.assertFalse(any(order.can_transition_to(s) for s in S.values))
        with self.assertRaises(ValidationError):
            order.transition_to(S.CONFIRMED)

    def test_confirmed_order_is_locked(self):
        add_stock(self.cola, 5, self.admin)
        order = make_sale(self.seller, lines=[(self.cola, 1)], confirm=True)
        order.notes = "changed"
        with self.assertRaises(ValidationError) as ctx:
            order.full_clean()
        self.assertIn("Only draft sales orders can be edited.", ctx.exception.message_dict["__all__"])
        item = order.items.get()
        item.quantity = 3
        with self.assertRaises(ValidationError):
            item.full_clean()

    def test_visible_to(self):
        mine = make_sale(self.seller)
        theirs = make_sale(self.other_seller)
        self.assertEqual(list(SalesOrder.objects.visible_to(self.seller)), [mine])
        self.assertEqual(set(SalesOrder.objects.visible_to(self.admin)), {mine, theirs})
        self.assertFalse(SalesOrder.objects.visible_to(make_user("norole")).exists())


class SalesOrderItemModelTests(SalesModelTestCase):
    def setUp(self):
        self.order = make_sale(self.seller)

    def item(self, **overrides):
        data = {"sales_order": self.order, "product": self.cola, "quantity": 2,
                "unit_price": Decimal("20.00")}
        data.update(overrides)
        return SalesOrderItem(**data)

    def test_valid_item_and_line_total(self):
        item = self.item(product=self.chips, quantity=3, unit_price=Decimal("0.10"))
        item.full_clean()
        item.save()
        self.assertEqual(item.line_total, Decimal("0.30"))  # exact, not 0.30000000000000004
        self.assertIsInstance(item.line_total, Decimal)

    def test_quantity_must_be_positive(self):
        with self.assertRaises(ValidationError):
            self.item(quantity=0).full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.item(quantity=0).save()

    def test_price_cannot_be_negative(self):
        with self.assertRaises(ValidationError):
            self.item(unit_price=Decimal("-1.00")).full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.item(unit_price=Decimal("-1.00")).save()
        self.item(unit_price=Decimal("0.00")).full_clean()  # free items allowed

    def test_unique_product_per_order(self):
        self.item().save()
        with self.assertRaises(ValidationError):
            self.item().full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.item().save()
        self.item(sales_order=make_sale(self.seller)).full_clean()  # other order: fine

    def test_inactive_product_rejected_even_for_existing_line(self):
        retired = make_product("OLD-1", is_active=False)
        with self.assertRaises(ValidationError):
            self.item(product=retired).full_clean()
        line = self.item()
        line.save()
        self.cola.is_active = False
        self.cola.save()
        line.refresh_from_db()
        with self.assertRaises(ValidationError) as ctx:
            line.full_clean()
        self.assertIn("product", ctx.exception.message_dict)

    def test_order_total(self):
        self.item(quantity=2).save()
        self.item(product=self.chips, quantity=7, unit_price=Decimal("0.10")).save()
        self.assertEqual(self.order.total, Decimal("40.70"))
