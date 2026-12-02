"""
Confirmed-sales performance is dated by confirmed_at (when the sale was
confirmed), not by order_date. order_date stays the business date shown on
the order.
"""

import datetime
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.sales.services import cancel_sales_order
from apps.sales.tests.factories import add_stock, confirm_at, local_time, make_product, make_sale

D = datetime.date
HOME = reverse("home")
SALES = reverse("dashboard:sales_report")
TODAY = D(2026, 12, 1)


class ConfirmationDateTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.other = make_user("seller2", role=SALES_EMPLOYEE)
        cls.cola = make_product("COLA-1", selling_price=Decimal("10.00"))
        add_stock(cls.cola, 500, cls.admin)

        # Ordered in November, confirmed in December (today, just after Indian midnight).
        cls.late = make_sale(cls.seller, lines=[(cls.cola, 3)], order_date=D(2026, 11, 20))
        confirm_at(cls.late, cls.seller, local_time(TODAY, 0, 5))                       # 30.00
        # Ordered and confirmed in November (yesterday, just before Indian midnight).
        cls.november = make_sale(cls.seller, lines=[(cls.cola, 1)], order_date=D(2026, 11, 30))
        confirm_at(cls.november, cls.seller, local_time(D(2026, 11, 30), 23, 55))       # 10.00
        # Another employee's sale today.
        cls.theirs = make_sale(cls.other, lines=[(cls.cola, 5)], confirm_on=TODAY)      # 50.00
        # Excluded: a draft dated today, and a sale confirmed today then cancelled.
        cls.draft = make_sale(cls.seller, lines=[(cls.cola, 7)], order_date=TODAY)
        cls.cancelled = make_sale(cls.seller, lines=[(cls.cola, 9)], confirm_on=TODAY)
        cancel_sales_order(cls.cancelled, cls.admin)

    def setUp(self):
        # Dashboard "today" is 1 Dec 2026 (Indian time).
        patcher = mock.patch("apps.dashboard.services.today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def numbers(self, response):
        return {o.number for o in response.context["page"].object_list}


class SalesReportConfirmationDateTests(ConfirmationDateTestCase):
    def test_november_order_confirmed_in_december_counts_in_december(self):
        self.client.force_login(self.admin)
        december = self.client.get(SALES, {"start": "2026-12-01", "end": "2026-12-31"})
        self.assertEqual(self.numbers(december), {self.late.number, self.theirs.number})
        self.assertEqual(december.context["summary"].value, Decimal("80.00"))
        november = self.client.get(SALES, {"start": "2026-11-01", "end": "2026-11-30"})
        self.assertEqual(self.numbers(november), {self.november.number})
        self.assertEqual(november.context["summary"].value, Decimal("10.00"))

    def test_order_date_is_preserved_and_shown(self):
        self.late.refresh_from_db()
        self.assertEqual(self.late.order_date, D(2026, 11, 20))  # confirmation didn't change it
        self.client.force_login(self.admin)
        response = self.client.get(SALES, {"start": "2026-12-01", "end": "2026-12-01"})
        self.assertContains(response, "20 Nov 2026")       # order date column
        self.assertContains(response, "1 Dec 2026, 00:05")  # confirmed, in Indian time
        detail = self.client.get(reverse("sales:sales_order_detail", args=[self.late.pk]))
        self.assertContains(detail, "Nov. 20, 2026")

    def test_filter_is_labelled_as_confirmation_date(self):
        self.client.force_login(self.seller)
        response = self.client.get(SALES)
        self.assertContains(response, "Confirmation date from")
        self.assertContains(response, "Confirmation date to")
        self.assertContains(response, "confirmation date")
        self.assertContains(response, "Asia/Kolkata")

    def test_single_day_boundaries(self):
        self.client.force_login(self.admin)
        nov_30 = self.client.get(SALES, {"start": "2026-11-30", "end": "2026-11-30"})
        self.assertEqual(self.numbers(nov_30), {self.november.number})   # 23:55 IST
        dec_1 = self.client.get(SALES, {"start": "2026-12-01", "end": "2026-12-01"})
        self.assertEqual(self.numbers(dec_1), {self.late.number, self.theirs.number})  # from 00:05
        open_end = self.client.get(SALES, {"start": "2026-12-01", "end": ""})
        self.assertEqual(self.numbers(open_end), {self.late.number, self.theirs.number})
        open_start = self.client.get(SALES, {"start": "", "end": "2026-11-30"})
        self.assertEqual(self.numbers(open_start), {self.november.number})

    def test_drafts_and_cancelled_excluded(self):
        self.client.force_login(self.admin)
        response = self.client.get(SALES, {"start": "", "end": ""})
        self.assertEqual(self.numbers(response), {self.late.number, self.november.number,
                                                  self.theirs.number})
        self.assertEqual(response.context["summary"].count, 3)
        self.assertEqual(response.context["summary"].value, Decimal("90.00"))

    def test_sales_employee_ownership_unchanged(self):
        self.client.force_login(self.seller)
        response = self.client.get(SALES, {"start": "", "end": ""})
        self.assertEqual(self.numbers(response), {self.late.number, self.november.number})
        self.assertEqual(response.context["summary"].value, Decimal("40.00"))
        self.assertNotContains(response, self.theirs.number)

    def test_ordered_newest_confirmation_first(self):
        self.client.force_login(self.seller)
        response = self.client.get(SALES, {"start": "", "end": ""})
        self.assertEqual([o.number for o in response.context["page"].object_list],
                         [self.late.number, self.november.number])


class DashboardConfirmationDateTests(ConfirmationDateTestCase):
    def test_administrator_today_and_month(self):
        self.client.force_login(self.admin)
        sales = self.client.get(HOME).context["sales"]
        # Today (1 Dec): the November-ordered sale confirmed at 00:05 plus seller2's sale.
        self.assertEqual((sales["today"].count, sales["today"].value), (2, Decimal("80.00")))
        # December: the 23:55 sale on 30 Nov belongs to November; cancelled/draft never count.
        self.assertEqual((sales["month"].count, sales["month"].value), (2, Decimal("80.00")))

    def test_sales_employee_today_and_month(self):
        self.client.force_login(self.seller)
        response = self.client.get(HOME)
        sales = response.context["sales"]
        self.assertEqual((sales["today"].count, sales["today"].value), (1, Decimal("30.00")))
        self.assertEqual((sales["month"].count, sales["month"].value), (1, Decimal("30.00")))
        self.assertContains(response, "By confirmation date")
        self.assertNotContains(response, "₹80.00")  # never the company-wide figure

    def test_month_boundary(self):
        with mock.patch("apps.dashboard.services.today", return_value=D(2026, 11, 30)):
            self.client.force_login(self.seller)
            sales = self.client.get(HOME).context["sales"]
        self.assertEqual((sales["today"].count, sales["today"].value), (1, Decimal("10.00")))
        self.assertEqual((sales["month"].count, sales["month"].value), (1, Decimal("10.00")))
