"""
Business dates follow the configured time zone (Asia/Kolkata, UTC+05:30),
not UTC: around Indian midnight and at month ends, "today", month periods,
default order dates and confirmed-sales totals must agree.
"""

import datetime
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.test import TestCase, override_settings

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.dashboard import services
from apps.dashboard.services import Period
from apps.sales.models import SalesOrder
from apps.sales.tests.factories import add_stock, confirm_at, make_product, make_sale

D = datetime.date
UTC = datetime.UTC


def utc(*args):
    return datetime.datetime(*args, tzinfo=UTC)


def clock(when):
    """Freeze Django's clock (timezone.now and everything derived from it)."""
    return mock.patch("django.utils.timezone.now", return_value=when)


# 2026-11-30 18:30 UTC is exactly midnight starting 1 December in India.
LAST_SECOND_OF_NOVEMBER_IST = utc(2026, 11, 30, 18, 29, 59)
FIRST_SECOND_OF_DECEMBER_IST = utc(2026, 11, 30, 18, 30, 0)


class ConfiguredZoneTests(TestCase):
    def test_default_business_time_zone(self):
        # .env doesn't set DJANGO_TIME_ZONE here, so the settings default applies.
        self.assertEqual(settings.TIME_ZONE, "Asia/Kolkata")
        self.assertTrue(settings.USE_TZ)  # stored in UTC, converted for dates

    def test_today_switches_at_indian_midnight_not_utc_midnight(self):
        with clock(LAST_SECOND_OF_NOVEMBER_IST):
            self.assertEqual(services.today(), D(2026, 11, 30))
            self.assertEqual(services.month_period(), Period(D(2026, 11, 1), D(2026, 11, 30)))
        with clock(FIRST_SECOND_OF_DECEMBER_IST):  # still 30 Nov in UTC
            self.assertEqual(services.today(), D(2026, 12, 1))
            self.assertEqual(services.month_period(), Period(D(2026, 12, 1), D(2026, 12, 31)))
            self.assertEqual(services.year_period(), Period(D(2026, 1, 1), D(2026, 12, 31)))

    def test_year_boundary(self):
        with clock(utc(2026, 12, 31, 18, 30)):  # 00:00 on 1 Jan 2027 in India
            self.assertEqual(services.today(), D(2027, 1, 1))
            self.assertEqual(services.year_period(), Period(D(2027, 1, 1), D(2027, 12, 31)))

    def test_local_midnight_is_1830_utc_previous_day(self):
        self.assertEqual(services.local_midnight(D(2026, 12, 1)), FIRST_SECOND_OF_DECEMBER_IST)

    @override_settings(TIME_ZONE="UTC")
    def test_zone_is_configurable(self):
        with clock(FIRST_SECOND_OF_DECEMBER_IST):
            self.assertEqual(services.today(), D(2026, 11, 30))
        self.assertEqual(services.local_midnight(D(2026, 12, 1)), utc(2026, 12, 1))


class LocalDateConsistencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.cola = make_product("COLA-1", selling_price=Decimal("10.00"))
        add_stock(cls.cola, 100, cls.admin)

    def test_default_order_date_uses_indian_date(self):
        with clock(FIRST_SECOND_OF_DECEMBER_IST):
            order = SalesOrder.objects.create(created_by=self.admin)
        self.assertEqual(order.order_date, D(2026, 12, 1))
        with clock(LAST_SECOND_OF_NOVEMBER_IST):
            order = SalesOrder.objects.create(created_by=self.admin)
        self.assertEqual(order.order_date, D(2026, 11, 30))

    def test_confirmations_either_side_of_indian_midnight(self):
        november = make_sale(self.admin, lines=[(self.cola, 1)])
        december = make_sale(self.admin, lines=[(self.cola, 2)])
        confirm_at(november, self.admin, LAST_SECOND_OF_NOVEMBER_IST)
        confirm_at(december, self.admin, FIRST_SECOND_OF_DECEMBER_IST)
        self.assertEqual(november.confirmed_at, LAST_SECOND_OF_NOVEMBER_IST)  # recorded exactly
        self.assertEqual(december.confirmed_at, FIRST_SECOND_OF_DECEMBER_IST)

        figures = services.sales_summaries(self.admin, {
            "nov_30": services.day_period(D(2026, 11, 30)),
            "dec_1": services.day_period(D(2026, 12, 1)),
            "november": services.month_period(D(2026, 11, 1)),
            "december": services.month_period(D(2026, 12, 1)),
        })
        # Both are 30 Nov in UTC, but one second apart either side of Indian midnight.
        self.assertEqual((figures["nov_30"].count, figures["nov_30"].value), (1, Decimal("10.00")))
        self.assertEqual((figures["dec_1"].count, figures["dec_1"].value), (1, Decimal("20.00")))
        self.assertEqual((figures["november"].count, figures["december"].count), (1, 1))

    def test_last_instant_of_month_stays_in_month(self):
        order = make_sale(self.admin, lines=[(self.cola, 3)])
        confirm_at(order, self.admin, utc(2026, 12, 31, 18, 29, 59, 999999))  # 23:59:59.999999 IST
        figures = services.sales_summaries(self.admin, {
            "december": services.month_period(D(2026, 12, 1)),
            "january": services.month_period(D(2027, 1, 1)),
        })
        self.assertEqual((figures["december"].count, figures["january"].count), (1, 0))
