"""Dashboard/report calculations against the real source-of-truth tables."""

import datetime
from decimal import Decimal
from unittest import mock

from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.dashboard import services
from apps.dashboard.services import Period
from apps.inventory.models import StockBalance
from apps.inventory.services import Adjustment, adjust_stock
from apps.products.models import Product
from apps.purchasing.models import PurchaseOrder
from apps.purchasing.services import receive_purchase_order
from apps.purchasing.tests.factories import make_order, make_supplier
from apps.sales.services import cancel_sales_order
from apps.sales.tests.factories import (
    add_stock,
    confirm_at,
    local_time,
    make_customer,
    make_product,
    make_sale,
)

D = datetime.date
TODAY = D(2026, 3, 31)  # last day of a month: exercises both boundaries


def frozen_today():
    return mock.patch("apps.dashboard.services.today", return_value=TODAY)


class PeriodTests(TestCase):
    def test_month_period_boundaries(self):
        self.assertEqual(services.month_period(D(2026, 3, 31)), Period(D(2026, 3, 1), D(2026, 3, 31)))
        self.assertEqual(services.month_period(D(2028, 2, 10)), Period(D(2028, 2, 1), D(2028, 2, 29)))
        self.assertEqual(services.month_period(D(2026, 12, 1)), Period(D(2026, 12, 1), D(2026, 12, 31)))
        self.assertEqual(services.day_period(TODAY), Period(TODAY, TODAY))
        self.assertEqual(services.year_period(TODAY), Period(D(2026, 1, 1), D(2026, 12, 31)))

    def test_today_uses_local_date(self):
        with mock.patch("django.utils.timezone.localdate", return_value=D(2030, 1, 2)):
            self.assertEqual(services.today(), D(2030, 1, 2))


class SalesFigureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.other = make_user("seller2", role=SALES_EMPLOYEE)
        cls.customer = make_customer("Asha Patel")
        cls.cola = make_product("COLA-1", selling_price=Decimal("20.00"))
        cls.chips = make_product("CHIP-1", selling_price=Decimal("5.50"))
        add_stock(cls.cola, 1000, cls.admin)
        add_stock(cls.chips, 1000, cls.admin)

        def sale(user, day, lines, customer=None, confirm=True):
            if confirm:  # confirmed at local noon on `day`, through the real service
                return make_sale(user, customer=customer, lines=lines, confirm_on=day)
            return make_sale(user, customer=customer, lines=lines, order_date=day)

        # Seller: today 2 sales (one walk-in), yesterday 1, first of month 1,
        # last day of previous month 1, next month 1 (outside "this month").
        sale(cls.seller, TODAY, [(cls.cola, 2), (cls.chips, 1)], customer=cls.customer)  # 45.50
        sale(cls.seller, TODAY, [(cls.chips, 2)])                                         # 11.00 walk-in
        sale(cls.seller, D(2026, 3, 30), [(cls.cola, 1)])                                 # 20.00
        sale(cls.seller, D(2026, 3, 1), [(cls.cola, 3)])                                  # 60.00
        sale(cls.seller, D(2026, 2, 28), [(cls.cola, 10)])                                # previous month
        sale(cls.seller, D(2026, 4, 1), [(cls.cola, 10)])                                 # next month
        # Excluded statuses: a draft today and a cancelled sale today.
        sale(cls.seller, TODAY, [(cls.cola, 50)], confirm=False)
        cancel_sales_order(sale(cls.seller, TODAY, [(cls.cola, 40)]), cls.admin)
        # Another employee's sale today.
        sale(cls.other, TODAY, [(cls.cola, 1)])                                           # 20.00

    def summaries(self, user):
        return services.sales_summaries(user, {"today": services.day_period(TODAY),
                                               "month": services.month_period(TODAY)})

    def test_sales_employee_sees_only_own_confirmed_sales(self):
        s = self.summaries(self.seller)
        self.assertEqual((s["today"].count, s["today"].value), (2, Decimal("56.50")))
        self.assertEqual((s["month"].count, s["month"].value), (4, Decimal("136.50")))

    def test_administrator_sees_all_employees(self):
        s = self.summaries(self.admin)
        self.assertEqual((s["today"].count, s["today"].value), (3, Decimal("76.50")))
        self.assertEqual((s["month"].count, s["month"].value), (5, Decimal("156.50")))

    def test_draft_and_cancelled_never_count(self):
        all_time = services.sales_summaries(self.admin, {"all": Period(None, None)})["all"]
        # 7 confirmed orders: 6 by seller1, 1 by seller2.
        self.assertEqual(all_time.count, 7)
        self.assertEqual(all_time.value, Decimal("156.50") + Decimal("400.00"))
        self.assertEqual(services.confirmed_sales(self.admin).count(), 7)

    def test_walk_in_sales_included(self):
        walk_in = services.confirmed_sales(self.seller).filter(customer__isnull=True, order_date=TODAY)
        self.assertEqual(walk_in.count(), 1)
        self.assertEqual(services.with_sale_totals(walk_in).get().order_total, Decimal("11.00"))

    def test_price_snapshots_not_current_prices(self):
        Product.objects.filter(pk=self.cola.pk).update(selling_price=Decimal("999.00"))
        self.assertEqual(self.summaries(self.seller)["month"].value, Decimal("136.50"))
        # A line deliberately priced away from the product price is valued at its snapshot.
        order = make_sale(self.seller, lines=[(self.chips, 1)], order_date=TODAY)
        order.items.update(unit_price=Decimal("1.25"))
        confirm_at(order, self.seller, local_time(TODAY, 9))
        self.assertEqual(self.summaries(self.seller)["today"].value, Decimal("57.75"))

    def test_user_without_sales_access_gets_nothing(self):
        nobody = make_user("norole")
        s = self.summaries(nobody)
        self.assertEqual((s["today"].count, s["month"].value), (0, Decimal("0.00")))

    def test_one_query_for_all_periods(self):
        with self.assertNumQueries(1):
            self.summaries(self.admin)

    def test_recent_sales_are_scoped_and_include_totals(self):
        recent = services.recent_sales(self.seller, limit=20)
        self.assertEqual({o.created_by_id for o in recent}, {self.seller.pk})
        self.assertEqual(len(recent), 8)  # all statuses, own orders only
        self.assertEqual(recent[0].order_total, Decimal("800.00"))  # newest: the cancelled one
        self.assertEqual(len(services.recent_sales(self.admin, limit=20)), 9)


class PurchaseFigureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.cola = make_product("COLA-1", cost_price=Decimal("10.00"))
        cls.chips = make_product("CHIP-1", cost_price=Decimal("2.50"))
        supplier = make_supplier()
        # Partially received: ordered 10×12.00 + 4×2.50 = 130.00; received 6×12.00 = 72.00.
        cls.partial = make_order(cls.admin, supplier=supplier, submit=True, order_date=D(2026, 3, 5),
                                 lines=[(cls.cola, 10, "12.00"), (cls.chips, 4)])
        receive_purchase_order(cls.partial, {cls.partial.items.get(product=cls.cola).pk: 6}, cls.admin)
        # Fully received: 5×10.00 = 50.00 both ways.
        cls.received = make_order(cls.admin, supplier=supplier, submit=True, order_date=D(2026, 3, 20),
                                  lines=[(cls.cola, 5)])
        receive_purchase_order(cls.received, {cls.received.items.get().pk: 5}, cls.admin)
        # Submitted, nothing received: 7×2.50 = 17.50 ordered, 0 received.
        cls.submitted = make_order(cls.admin, supplier=supplier, submit=True, order_date=D(2026, 2, 1),
                                   lines=[(cls.chips, 7)])
        # Draft: 100×10.00 ordered on paper; never counts as received.
        cls.draft = make_order(cls.admin, supplier=supplier, order_date=D(2026, 3, 10),
                               lines=[(cls.cola, 100)])

    def totals(self, order):
        return services.with_purchase_totals(PurchaseOrder.objects.filter(pk=order.pk)).get()

    def test_per_order_values_use_unit_cost_snapshots(self):
        Product.objects.update(cost_price=Decimal("999.00"))  # current costs are irrelevant
        expected = {self.partial: ("130.00", "72.00"), self.received: ("50.00", "50.00"),
                    self.submitted: ("17.50", "0.00"), self.draft: ("1000.00", "0.00")}
        for order, (ordered, received) in expected.items():
            with self.subTest(order=order.number):
                row = self.totals(order)
                self.assertEqual((row.ordered_value, row.received_value), (Decimal(ordered), Decimal(received)))

    def test_draft_never_counts_as_received_even_if_data_says_so(self):
        # Defensive: even an inconsistent draft line with a received quantity is ignored.
        self.draft.items.update(quantity_received=50)
        self.assertEqual(self.totals(self.draft).received_value, Decimal("0.00"))
        summary = services.purchase_summary(PurchaseOrder.objects.filter(pk=self.draft.pk))
        self.assertEqual(summary.received_value, Decimal("0.00"))

    def test_summary(self):
        non_draft = PurchaseOrder.objects.exclude(status="draft")
        summary = services.purchase_summary(non_draft)
        self.assertEqual(summary.count, 3)
        self.assertEqual(summary.ordered_value, Decimal("197.50"))
        self.assertEqual(summary.received_value, Decimal("122.00"))
        self.assertEqual(summary.outstanding_value, Decimal("75.50"))
        march = non_draft.filter(Period(D(2026, 3, 1), D(2026, 3, 31)).as_filter("order_date"))
        self.assertEqual(services.purchase_summary(march).ordered_value, Decimal("180.00"))
        empty = services.purchase_summary(PurchaseOrder.objects.none())
        self.assertEqual((empty.count, empty.ordered_value, empty.received_value),
                         (0, Decimal("0.00"), Decimal("0.00")))


class StockFigureTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)

        def product(sku, stock, threshold, **extra):
            p = make_product(sku, name=f"Item {sku}", low_stock_threshold=threshold, **extra)
            if stock:
                add_stock(p, stock, cls.admin)
            return p

        cls.plenty = product("A-1", 50, 10)    # in stock
        cls.edge = product("A-2", 10, 10)      # low: at threshold
        cls.one = product("A-3", 1, 10)        # low
        cls.never = product("A-4", 0, 10)      # out: no StockBalance row
        cls.zero = product("A-5", 4, 10)       # out: balance row at 0
        adjust_stock(product=cls.zero, direction=Adjustment.DECREASE, quantity=4, reason="Count",
                     user=cls.admin)
        cls.retired = product("A-6", 7, 10)  # inactive (below): excluded
        Product.objects.filter(pk=cls.retired.pk).update(is_active=False)

    def test_summary(self):
        self.assertFalse(StockBalance.objects.filter(product=self.never).exists())
        summary = services.stock_summary()
        self.assertEqual(summary, services.StockSummary(products=5, units=61, in_stock=1,
                                                        low_stock=2, out_of_stock=2))

    def test_summary_is_one_query(self):
        with self.assertNumQueries(1):
            services.stock_summary()

    def test_attention_list_orders_by_quantity(self):
        names = [p.sku for p in services.products_needing_attention()]
        self.assertEqual(names, ["A-4", "A-5", "A-3", "A-2"])
        self.assertEqual(len(services.products_needing_attention(limit=2)), 2)

    def test_empty_database(self):
        Product.objects.update(is_active=False)
        self.assertEqual(services.stock_summary(), services.StockSummary(0, 0, 0, 0, 0))
        self.assertEqual(services.products_needing_attention(), [])
