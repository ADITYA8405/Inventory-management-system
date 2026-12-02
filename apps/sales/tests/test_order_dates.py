"""
Order dates: Sales Employees can't choose one (the server sets it); an
Administrator may record an earlier date but not a future one.
"""

import datetime
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.sales.models import SalesOrder

from .factories import add_stock, make_product, make_sale


def url(name, *args):
    return reverse(f"sales:sales_order_{name}", args=args)


def form_data(order_date, **extra):
    data = {"customer": "", "order_date": order_date, "notes": "",
            "items-TOTAL_FORMS": "0", "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0", "items-MAX_NUM_FORMS": "1000"}
    data.update(extra)
    return data


class OrderDateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.cola = make_product("COLA-1", selling_price=Decimal("10.00"))
        add_stock(cls.cola, 50, cls.admin)

    def setUp(self):
        self.today = timezone.localdate()

    def days(self, n):
        return (self.today + datetime.timedelta(days=n)).isoformat()

    def latest(self):
        return SalesOrder.objects.order_by("-pk").first()

    def test_sales_employee_cannot_choose_a_date_on_create(self):
        self.client.force_login(self.seller)
        for tampered in (self.days(-30), self.days(-1), self.days(1), self.days(400),
                         "1999-01-01", "not-a-date", ""):
            with self.subTest(order_date=tampered):
                response = self.client.post(url("create"), form_data(tampered))
                order = self.latest()
                self.assertRedirects(response, url("detail", order.pk))
                self.assertEqual(order.order_date, self.today)  # server's date, input ignored
                self.assertEqual(order.created_by, self.seller)

    def test_sales_employee_cannot_change_date_on_edit(self):
        draft = make_sale(self.seller, lines=[(self.cola, 1)], order_date=self.today - datetime.timedelta(days=2))
        self.client.force_login(self.seller)
        data = form_data(self.days(-60), notes="edited", **{
            "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "1",
            "items-0-id": draft.items.get().pk, "items-0-product": self.cola.pk, "items-0-quantity": "2"})
        self.assertRedirects(self.client.post(url("edit", draft.pk), data), url("detail", draft.pk))
        draft.refresh_from_db()
        self.assertEqual(draft.notes, "edited")  # the edit itself was saved...
        self.assertEqual(draft.order_date, self.today - datetime.timedelta(days=2))  # ...the date wasn't

    def test_sales_employee_sees_date_as_read_only(self):
        self.client.force_login(self.seller)
        response = self.client.get(url("create"))
        self.assertTrue(response.context["form"].fields["order_date"].disabled)
        self.assertContains(response, "Set automatically to the day the order is created.")

    def test_administrator_may_record_an_earlier_date(self):
        self.client.force_login(self.admin)
        response = self.client.post(url("create"), form_data(self.days(-10)))
        order = self.latest()
        self.assertRedirects(response, url("detail", order.pk))
        self.assertEqual(order.order_date, self.today - datetime.timedelta(days=10))
        self.assertFalse(self.client.get(url("create")).context["form"].fields["order_date"].disabled)

    def test_administrator_may_use_today(self):
        self.client.force_login(self.admin)
        self.client.post(url("create"), form_data(self.today.isoformat()))
        self.assertEqual(self.latest().order_date, self.today)

    def test_administrator_cannot_choose_a_future_date(self):
        self.client.force_login(self.admin)
        before = SalesOrder.objects.count()
        response = self.client.post(url("create"), form_data(self.days(1)))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].errors["order_date"],
                         ["The order date can't be in the future."])
        self.assertEqual(SalesOrder.objects.count(), before)

    def test_administrator_edit_of_a_sellers_draft(self):
        draft = make_sale(self.seller, lines=[(self.cola, 1)])
        self.client.force_login(self.admin)
        data = form_data(self.days(-3), **{
            "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "1",
            "items-0-id": draft.items.get().pk, "items-0-product": self.cola.pk, "items-0-quantity": "1"})
        self.assertRedirects(self.client.post(url("edit", draft.pk), data), url("detail", draft.pk))
        draft.refresh_from_db()
        self.assertEqual(draft.order_date, self.today - datetime.timedelta(days=3))
        self.assertEqual(draft.created_by, self.seller)  # ownership unchanged

    def test_confirmed_orders_stay_locked(self):
        order = make_sale(self.seller, lines=[(self.cola, 1)], confirm=True)
        self.client.force_login(self.admin)
        response = self.client.post(url("edit", order.pk), form_data(self.days(-5)))
        self.assertRedirects(response, url("detail", order.pk))
        order.refresh_from_db()
        self.assertEqual(order.order_date, self.today)
