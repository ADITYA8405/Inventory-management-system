import datetime
from decimal import Decimal
from unittest import mock

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.dashboard.services import Period
from apps.dashboard.views import PER_PAGE
from apps.products.models import Product
from apps.products.tests.factories import make_category
from apps.purchasing.services import receive_purchase_order
from apps.purchasing.tests.factories import make_order, make_supplier
from apps.sales.services import cancel_sales_order
from apps.sales.tests.factories import add_stock, make_customer, make_product, make_sale

D = datetime.date
TODAY = D(2026, 3, 31)
HOME = reverse("home")
SALES = reverse("dashboard:sales_report")
PURCHASES = reverse("dashboard:purchase_report")
INVENTORY = reverse("dashboard:inventory_report")
COST = "13.37"  # every product's cost price: must never reach a Sales Employee


class DashboardTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.other = make_user("seller2", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.customer = make_customer("Asha Patel")
        cls.rival_customer = make_customer("Rival Customer Ltd")
        drinks = make_category("Drinks")
        cls.cola = make_product("COLA-1", name="Cola", category=drinks, selling_price=Decimal("20.00"),
                                cost_price=Decimal(COST), low_stock_threshold=10)
        cls.juice = make_product("JUICE-1", name="Juice", category=drinks, selling_price=Decimal("7.25"),
                                 cost_price=Decimal(COST), low_stock_threshold=5)
        cls.tea = make_product("TEA-1", name="Tea", category=make_category("Hot"),
                               cost_price=Decimal(COST))  # never received: out of stock
        add_stock(cls.cola, 500, cls.admin)
        add_stock(cls.juice, 9, cls.admin)

        cls.mine_today = make_sale(cls.seller, customer=cls.customer, lines=[(cls.cola, 2)],
                                   confirm_on=TODAY)                       # 40.00
        cls.walk_in = make_sale(cls.seller, lines=[(cls.juice, 2)], confirm_on=TODAY)                                       # 14.50
        cls.mine_earlier = make_sale(cls.seller, lines=[(cls.cola, 1)], confirm_on=D(2026, 3, 1))                          # 20.00
        cls.mine_last_month = make_sale(cls.seller, lines=[(cls.cola, 5)], confirm_on=D(2026, 2, 28))                      # 100.00
        cls.mine_draft = make_sale(cls.seller, lines=[(cls.cola, 30)], order_date=TODAY)
        cls.mine_cancelled = make_sale(cls.seller, lines=[(cls.cola, 40)], confirm_on=TODAY)
        cancel_sales_order(cls.mine_cancelled, cls.admin)
        cls.theirs = make_sale(cls.other, customer=cls.rival_customer, lines=[(cls.cola, 3)],
                               confirm_on=TODAY)                          # 60.00

        cls.po = make_order(cls.admin, supplier=make_supplier("Fresh Farms"), submit=True,
                            order_date=D(2026, 3, 10), lines=[(cls.cola, 10, "4.00")])
        receive_purchase_order(cls.po, {cls.po.items.get().pk: 4}, cls.admin)

    def setUp(self):
        patcher = mock.patch("apps.dashboard.services.today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def login(self, user):
        self.client.force_login(user)


class AccessTests(DashboardTestCase):
    def test_anonymous_redirected_to_login(self):
        for path in (HOME, SALES, PURCHASES, INVENTORY):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("login"), response.url)

    def test_sales_employee_blocked_from_admin_reports(self):
        self.login(self.seller)
        for path in (PURCHASES, f"{PURCHASES}?start=2000-01-01&end=2100-12-31&status=received",
                     INVENTORY, f"{INVENTORY}?status=low_stock"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

    def test_user_without_role(self):
        self.login(self.no_role)
        for path in (SALES, PURCHASES, INVENTORY):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        response = self.client.get(HOME)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No role assigned")
        for hidden in ("Sales today", "Units in stock", "Recent purchase orders", SALES, PURCHASES):
            self.assertNotContains(response, hidden)

    def test_reports_are_get_only(self):
        self.login(self.admin)
        for path in (HOME, SALES, PURCHASES, INVENTORY):
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path).status_code, 405)

    def test_navigation_menu_by_permission(self):
        self.login(self.admin)
        response = self.client.get(HOME)
        for path in (SALES, PURCHASES, INVENTORY):
            self.assertContains(response, f'href="{path}"')
        self.login(self.seller)
        response = self.client.get(reverse("products:product_list"))
        self.assertContains(response, f'href="{SALES}"')
        self.assertNotContains(response, PURCHASES)
        self.assertNotContains(response, INVENTORY)


class AdministratorDashboardTests(DashboardTestCase):
    def test_metrics(self):
        self.login(self.admin)
        response = self.client.get(HOME)
        self.assertEqual(response.status_code, 200)
        ctx = response.context
        self.assertTrue(ctx["sales_scope_all"])
        # Today: 40.00 + 14.50 (walk-in) + 60.00 (other employee); draft and cancelled excluded.
        self.assertEqual((ctx["sales"]["today"].count, ctx["sales"]["today"].value), (3, Decimal("114.50")))
        self.assertEqual((ctx["sales"]["month"].count, ctx["sales"]["month"].value), (4, Decimal("134.50")))
        stock = ctx["stock"]
        # Cola 500 + 4 received on the PO - 2 - 1 - 5 - 3 = 493 (the cancelled sale was
        # restored, the draft never deducted); juice 9 - 2 = 7 > threshold 5; tea never
        # received: 0, out of stock.
        self.assertEqual((stock.products, stock.units, stock.low_stock, stock.out_of_stock), (3, 500, 0, 1))
        self.assertEqual([p.sku for p in ctx["attention"]], ["TEA-1"])
        self.assertEqual(ctx["recent_purchases"][0].pk, self.po.pk)  # newest (add_stock made older ones)
        self.assertEqual(ctx["recent_purchases"][0].ordered_value, Decimal("40.00"))
        for text in ("₹114.50", "₹134.50", "Confirmed sales (all employees)", "Recent purchase orders",
                     "Fresh Farms", "Partially received", "Needs restocking", "Tea", "Out of stock",
                     self.theirs.number, "seller2"):
            self.assertContains(response, text)

    def test_low_stock_appears_in_attention_list(self):
        Product.objects.filter(pk=self.juice.pk).update(low_stock_threshold=7)  # 7 <= 7: low
        self.login(self.admin)
        ctx = self.client.get(HOME).context
        self.assertEqual(ctx["stock"].low_stock, 1)
        self.assertEqual([p.sku for p in ctx["attention"]], ["TEA-1", "JUICE-1"])

    def test_empty_states(self):
        self.login(make_user("admin2", role=ADMINISTRATOR))
        Product.objects.filter(pk=self.tea.pk).update(is_active=False)
        with mock.patch("apps.dashboard.services.recent_purchase_orders", return_value=[]), \
                mock.patch("apps.dashboard.services.recent_sales", return_value=[]):
            response = self.client.get(HOME)
        self.assertContains(response, "No sales yet.")
        self.assertContains(response, "No purchase orders yet.")
        self.assertContains(response, "All active products are above their low-stock threshold.")

    def test_query_count_is_constant(self):
        add_stock(self.juice, 50, self.admin)
        self.login(self.admin)
        self.client.get(HOME)  # warm up
        with CaptureQueriesContext(connection) as baseline:
            self.client.get(HOME)
        for i in range(6):
            make_sale(self.other, customer=make_customer(f"C{i}"), lines=[(self.cola, 1), (self.juice, 1)],
                      confirm_on=TODAY)
            make_order(self.admin, supplier=make_supplier(f"S{i}"), lines=[(self.tea, 1)])
            make_product(f"NEW-{i}", category=make_category(f"Cat{i}"))
        with self.assertNumQueries(len(baseline.captured_queries)):
            self.client.get(HOME)


class SalesEmployeeDashboardTests(DashboardTestCase):
    def test_own_metrics_only(self):
        self.login(self.seller)
        response = self.client.get(HOME)
        ctx = response.context
        self.assertFalse(ctx["sales_scope_all"])
        self.assertEqual((ctx["sales"]["today"].count, ctx["sales"]["today"].value), (2, Decimal("54.50")))
        self.assertEqual((ctx["sales"]["month"].count, ctx["sales"]["month"].value), (3, Decimal("74.50")))
        self.assertContains(response, "My confirmed sales")
        self.assertNotContains(response, "all employees")
        # Company-wide totals (114.50 / 134.50) and the other employee's sale never appear.
        for hidden in ("114.50", "134.50", self.theirs.number, "Rival Customer", "seller2"):
            self.assertNotContains(response, hidden)

    def test_recent_sales_are_own(self):
        self.login(self.seller)
        recent = self.client.get(HOME).context["recent_sales"]
        self.assertTrue(recent)
        self.assertEqual({o.created_by_id for o in recent}, {self.seller.pk})

    def test_stock_visible_but_no_purchasing_or_costs(self):
        self.login(self.seller)
        response = self.client.get(HOME)
        self.assertEqual(response.context["stock"].out_of_stock, 1)
        self.assertContains(response, "Needs restocking")
        self.assertContains(response, reverse("inventory:stock_detail", args=[self.tea.pk]))
        self.assertNotIn("recent_purchases", response.context)
        for hidden in ("Recent purchase orders", "Fresh Farms", self.po.number, COST, "/purchasing/",
                       PURCHASES, INVENTORY):
            self.assertNotContains(response, hidden)

    def test_another_seller_with_no_sales(self):
        self.login(make_user("seller3", role=SALES_EMPLOYEE))
        response = self.client.get(HOME)
        self.assertEqual(response.context["sales"]["month"].count, 0)
        self.assertContains(response, "₹0.00")
        self.assertContains(response, "No sales yet.")


class SalesReportTests(DashboardTestCase):
    def numbers(self, response):
        return [o.number for o in response.context["page"].object_list]

    def test_default_period_is_current_month(self):
        self.login(self.admin)
        response = self.client.get(SALES)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["period"], Period(D(2026, 3, 1), D(2026, 3, 31)))
        self.assertEqual(set(self.numbers(response)),
                         {self.mine_today.number, self.walk_in.number, self.mine_earlier.number,
                          self.theirs.number})
        self.assertEqual((response.context["summary"].count, response.context["summary"].value),
                         (4, Decimal("134.50")))
        self.assertContains(response, "₹134.50")
        self.assertContains(response, "Walk-in customer")

    def test_confirmed_only(self):
        self.login(self.admin)
        response = self.client.get(SALES, {"start": "", "end": ""})  # all dates
        numbers = self.numbers(response)
        self.assertNotIn(self.mine_draft.number, numbers)
        self.assertNotIn(self.mine_cancelled.number, numbers)
        self.assertEqual(len(numbers), 5)
        self.assertEqual(response.context["summary"].value, Decimal("234.50"))
        self.assertContains(response, "All dates")

    def test_sales_employee_sees_only_own_sales(self):
        self.login(self.seller)
        response = self.client.get(SALES, {"start": "2000-01-01", "end": "2100-12-31"})
        self.assertEqual(set(self.numbers(response)),
                         {self.mine_today.number, self.walk_in.number, self.mine_earlier.number,
                          self.mine_last_month.number})
        self.assertEqual(response.context["summary"].value, Decimal("174.50"))
        self.assertContains(response, "My sales report")
        for hidden in (self.theirs.number, "Rival Customer", "seller2", "234.50"):
            self.assertNotContains(response, hidden)

    def test_date_boundaries_inclusive(self):
        self.login(self.admin)
        cases = [({"start": "2026-03-31", "end": "2026-03-31"}, 3, "114.50"),
                 ({"start": "2026-03-01", "end": "2026-03-01"}, 1, "20.00"),
                 ({"start": "2026-02-28", "end": "2026-03-01"}, 2, "120.00"),
                 ({"start": "2026-03-02"}, 3, "114.50"),        # open end
                 ({"end": "2026-02-28"}, 1, "100.00"),          # open start
                 ({"start": "2026-04-01", "end": "2026-04-30"}, 0, "0.00")]
        for params, count, value in cases:
            with self.subTest(params=params):
                summary = self.client.get(SALES, params).context["summary"]
                self.assertEqual((summary.count, summary.value), (count, Decimal(value)))

    def test_snapshot_prices(self):
        Product.objects.update(selling_price=Decimal("999.99"))
        self.login(self.admin)
        response = self.client.get(SALES)
        self.assertEqual(response.context["summary"].value, Decimal("134.50"))
        totals = {o.number: o.order_total for o in response.context["page"].object_list}
        self.assertEqual(totals[self.walk_in.number], Decimal("14.50"))

    def test_invalid_dates_fall_back_to_current_month(self):
        self.login(self.admin)
        bad_inputs = [
            {"start": "2026-03-31", "end": "2026-03-01"},  # reversed
            {"start": "not-a-date"},
            {"start": "2026-02-30"},
            {"end": "0001-01-01"},
            {"start": "1999-12-31"},
            {"end": "9999-12-31"},
            {"start": "2026-03-01' OR 1=1 --"},
            {"start": "<script>alert(1)</script>"},
            {"start": "2026-03-01" * 50},
        ]
        for params in bad_inputs:
            with self.subTest(params=params):
                response = self.client.get(SALES, params)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["form"].is_valid())
                self.assertEqual(response.context["period"], Period(D(2026, 3, 1), D(2026, 3, 31)))
                self.assertEqual(response.context["summary"].count, 4)
                self.assertContains(response, "Showing the current month instead.")
                self.assertNotContains(response, "<script>alert(1)</script>")

    def test_pagination_keeps_filters(self):
        for _ in range(PER_PAGE + 3):
            make_sale(self.seller, lines=[(self.cola, 1)], confirm_on=D(2026, 1, 15))
        self.login(self.seller)
        params = {"start": "2026-01-01", "end": "2026-01-31"}
        response = self.client.get(SALES, params)
        self.assertEqual(len(response.context["page"].object_list), PER_PAGE)
        self.assertEqual(response.context["summary"].count, PER_PAGE + 3)  # summary covers all pages
        self.assertContains(response, "start=2026-01-01&amp;end=2026-01-31&amp;page=2")
        page2 = self.client.get(SALES, {**params, "page": 2})
        self.assertEqual(len(page2.context["page"].object_list), 3)
        for page in ("999", "abc", "-1"):
            self.assertEqual(self.client.get(SALES, {**params, "page": page}).status_code, 200)

    def test_query_count_independent_of_rows(self):
        add_stock(self.juice, 50, self.admin)
        self.login(self.admin)
        params = {"start": "2000-01-01", "end": "2100-12-31"}
        self.client.get(SALES, params)  # warm up
        with CaptureQueriesContext(connection) as baseline:
            self.client.get(SALES, params)
        for i in range(8):
            make_sale(self.other, customer=make_customer(f"C{i}"), lines=[(self.cola, 1), (self.juice, 1)],
                      confirm_on=TODAY)
        with self.assertNumQueries(len(baseline.captured_queries)):
            self.client.get(SALES, params)

    def test_presets_and_reset(self):
        self.login(self.admin)
        response = self.client.get(SALES, {"start": "2026-03-31", "end": "2026-03-31"})
        self.assertContains(response, "start=2026-03-31&amp;end=2026-03-31")        # Today
        self.assertContains(response, "start=2026-02-01&amp;end=2026-02-28")        # Last month
        self.assertContains(response, "start=2026-01-01&amp;end=2026-12-31")        # This year
        self.assertContains(response, f'href="{SALES}">Reset</a>')


class PurchaseReportTests(DashboardTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        supplier = make_supplier("Hill Traders")
        cls.received = make_order(cls.admin, supplier=supplier, submit=True, order_date=D(2026, 3, 31),
                                  lines=[(cls.juice, 3, "2.00")])
        receive_purchase_order(cls.received, {cls.received.items.get().pk: 3}, cls.admin)
        cls.february = make_order(cls.admin, supplier=supplier, submit=True, order_date=D(2026, 2, 28),
                                  lines=[(cls.tea, 8, "1.50")])
        cls.draft = make_order(cls.admin, supplier=supplier, order_date=D(2026, 3, 15),
                               lines=[(cls.tea, 100, "1.00")])

    def get(self, **params):
        self.login(self.admin)
        response = self.client.get(PURCHASES, params)
        self.assertEqual(response.status_code, 200)
        return response

    def rows(self, response):
        return {o.number: (o.ordered_value, o.received_value) for o in response.context["page"].object_list}

    def test_default_month_excludes_drafts(self):
        response = self.get()
        # Plus the receipts add_stock() created today (real dates, outside the frozen month).
        rows = self.rows(response)
        self.assertEqual(rows[self.po.number], (Decimal("40.00"), Decimal("16.00")))
        self.assertEqual(rows[self.received.number], (Decimal("6.00"), Decimal("6.00")))
        self.assertNotIn(self.draft.number, rows)
        self.assertNotIn(self.february.number, rows)
        summary = response.context["summary"]
        self.assertEqual((summary.count, summary.ordered_value, summary.received_value,
                          summary.outstanding_value),
                         (2, Decimal("46.00"), Decimal("22.00"), Decimal("24.00")))
        for text in ("Ordered value", "Received value", "₹46.00", "₹22.00", "₹24.00", "Hill Traders"):
            self.assertContains(response, text)

    def test_status_filter(self):
        response = self.get(status="draft")
        self.assertEqual(self.rows(response), {self.draft.number: (Decimal("100.00"), Decimal("0.00"))})
        self.assertEqual(response.context["summary"].received_value, Decimal("0.00"))
        response = self.get(status="received", start="", end="")
        self.assertIn(self.received.number, self.rows(response))
        self.assertNotIn(self.po.number, self.rows(response))
        response = self.get(status="bogus'; DROP TABLE x; --")
        self.assertEqual(response.context["status"], "")
        self.assertNotIn(self.draft.number, self.rows(response))

    def test_date_range(self):
        response = self.get(start="2026-02-01", end="2026-02-28")
        self.assertEqual(self.rows(response), {self.february.number: (Decimal("12.00"), Decimal("0.00"))})
        response = self.get(start="2026-03-31", end="2026-03-01")
        self.assertFalse(response.context["form"].is_valid())
        self.assertContains(response, "The start date must be on or before the end date.")

    def test_unit_cost_snapshots(self):
        Product.objects.update(cost_price=Decimal("500.00"))
        self.assertEqual(self.get().context["summary"].ordered_value, Decimal("46.00"))

    def test_empty_state(self):
        response = self.get(start="2030-01-01", end="2030-01-31")
        self.assertContains(response, "No purchase orders in this period.")
        self.assertEqual(response.context["summary"].ordered_value, Decimal("0.00"))

    def test_pagination(self):
        supplier = make_supplier("Bulk")
        for _ in range(PER_PAGE + 1):
            make_order(self.admin, supplier=supplier, submit=True, order_date=D(2025, 6, 1),
                       lines=[(self.cola, 1, "1.00")])
        response = self.get(start="2025-06-01", end="2025-06-30")
        self.assertEqual(len(response.context["page"].object_list), PER_PAGE)
        self.assertEqual(response.context["summary"].count, PER_PAGE + 1)
        self.assertEqual(response.context["summary"].ordered_value, Decimal("21.00"))
        page2 = self.client.get(PURCHASES, {"start": "2025-06-01", "end": "2025-06-30", "page": 2})
        self.assertEqual(len(page2.context["page"].object_list), 1)


class InventoryReportTests(DashboardTestCase):
    def get(self, **params):
        self.login(self.admin)
        response = self.client.get(INVENTORY, params)
        self.assertEqual(response.status_code, 200)
        return response

    def skus(self, response):
        return [p.sku for p in response.context["page"].object_list]

    def test_rows_and_order(self):
        Product.objects.filter(pk=self.juice.pk).update(low_stock_threshold=7)  # 7: low
        retired = make_product("OLD-1", name="Retired")
        Product.objects.filter(pk=retired.pk).update(is_active=False)
        response = self.get()
        self.assertEqual(self.skus(response), ["TEA-1", "JUICE-1", "COLA-1"])  # out, low, in
        rows = {p.sku: (p.stock_quantity, p.stock_status) for p in response.context["page"].object_list}
        self.assertEqual(rows, {"TEA-1": (0, "out_of_stock"), "JUICE-1": (7, "low_stock"),
                                "COLA-1": (493, "in_stock")})
        self.assertContains(response, 'class="table-danger"')
        self.assertContains(response, 'class="table-warning"')
        summary = response.context["summary"]
        self.assertEqual((summary.products, summary.units, summary.in_stock, summary.low_stock,
                          summary.out_of_stock), (3, 500, 1, 1, 1))
        self.assertNotContains(response, COST)

    def test_status_boundaries(self):
        for threshold, expected in ((6, "in_stock"), (7, "low_stock"), (8, "low_stock")):
            with self.subTest(threshold=threshold):
                Product.objects.filter(pk=self.juice.pk).update(low_stock_threshold=threshold)
                row = self.get(q="JUICE-1").context["page"].object_list[0]
                self.assertEqual(row.stock_status, expected)

    def test_filters(self):
        self.assertEqual(self.skus(self.get(q="tea")), ["TEA-1"])
        self.assertEqual(self.skus(self.get(q="juice-1")), ["JUICE-1"])
        self.assertEqual(self.skus(self.get(status="out_of_stock")), ["TEA-1"])
        self.assertEqual(self.skus(self.get(status="in_stock")), ["JUICE-1", "COLA-1"])
        self.assertEqual(self.skus(self.get(category=self.tea.category_id)), ["TEA-1"])
        response = self.get(category=self.cola.category_id, status="out_of_stock")
        self.assertEqual(self.skus(response), [])
        self.assertContains(response, "No products match these filters.")
        self.assertEqual(response.context["summary"].products, 0)
        self.assertContains(response, f'href="{INVENTORY}">Reset</a>')

    def test_invalid_filters_ignored(self):
        for params in ({"category": "abc"}, {"category": "-5"}, {"category": "99999999999999999999"},
                       {"status": "everything"}, {"q": "x" * 5000}, {"page": "zzz"}):
            with self.subTest(params=params):
                response = self.get(**params)
                if "q" in params:
                    self.assertEqual(response.context["filters"].query, "x" * 100)
                else:
                    self.assertEqual(len(self.skus(response)), 3)

    def test_pagination_and_query_count(self):
        self.get()  # warm up session and content-type caches
        with CaptureQueriesContext(connection) as baseline:
            self.get()
        for i in range(PER_PAGE):
            make_product(f"BULK-{i:02d}", category=make_category(f"Bulk {i}"))
        with self.assertNumQueries(len(baseline.captured_queries)):
            response = self.get()
        self.assertEqual(len(response.context["page"].object_list), PER_PAGE)
        self.assertEqual(response.context["summary"].products, PER_PAGE + 3)
        self.assertEqual(len(self.client.get(INVENTORY, {"page": 2}).context["page"].object_list), 3)
