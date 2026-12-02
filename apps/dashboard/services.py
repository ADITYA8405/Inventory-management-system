"""
Read-only figures for the dashboard and reports, calculated from the
existing source of truth with aggregate queries. Nothing is cached or
stored.

    Sales value      SUM(SalesOrderItem.quantity * unit_price) - the price
                     snapshot on each line, never the current selling price.
    Ordered value    SUM(PurchaseOrderItem.quantity_ordered * unit_cost)
    Received value   SUM(PurchaseOrderItem.quantity_received * unit_cost),
                     never counting draft orders.
    Stock            StockBalance via inventory.services.with_stock_status();
                     products without a balance count as 0.

Sales figures count CONFIRMED orders only (drafts and cancellations never
contribute; walk-in sales do) and are dated by SalesOrder.confirmed_at, the
moment the sale was confirmed (set by the server, so it can't be backdated).
order_date stays the business date shown on the order. A day or month is
taken in the configured TIME_ZONE (Asia/Kolkata by default): from local
midnight to the next local midnight. Sales figures are always scoped with
SalesOrder.objects.visible_to(user), so a Sales Employee only ever gets
their own sales, never company-wide totals.
"""

import calendar
import datetime
from dataclasses import dataclass
from decimal import Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.inventory.services import StockStatus, with_stock_status
from apps.products.models import Product
from apps.purchasing.models import PurchaseOrder, PurchaseOrderItem
from apps.sales.models import SalesOrder

ZERO = Decimal("0.00")
MONEY_OUTPUT = DecimalField(max_digits=14, decimal_places=2)


def _money(expression):
    return Coalesce(expression, Value(ZERO), output_field=MONEY_OUTPUT)


def _product(a, b):
    return ExpressionWrapper(F(a) * F(b), output_field=MONEY_OUTPUT)


# --- Periods ------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    start: datetime.date | None  # None: unbounded
    end: datetime.date | None

    def as_filter(self, field):
        """Inclusive filter on a DateField."""
        lookups = {}
        if self.start:
            lookups[f"{field}__gte"] = self.start
        if self.end:
            lookups[f"{field}__lte"] = self.end
        return Q(**lookups)

    def as_datetime_filter(self, field):
        """
        Filter on a DateTimeField for the same local days: from local midnight
        of `start` up to (not including) local midnight after `end`, in the
        current time zone. A plain range on the stored UTC value, so it can
        use an index and has no gap or overlap at day boundaries.
        """
        lookups = {}
        if self.start:
            lookups[f"{field}__gte"] = local_midnight(self.start)
        if self.end:
            lookups[f"{field}__lt"] = local_midnight(self.end + datetime.timedelta(days=1))
        return Q(**lookups)


def local_midnight(day):
    """The aware datetime at 00:00 on `day` in the current time zone."""
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


def today():
    """Today's date in the configured time zone (not UTC)."""
    return timezone.localdate()


def day_period(day=None):
    day = day or today()
    return Period(day, day)


def month_period(day=None):
    """The whole calendar month containing `day` (first to last day)."""
    day = day or today()
    last = calendar.monthrange(day.year, day.month)[1]
    return Period(day.replace(day=1), day.replace(day=last))


def year_period(day=None):
    day = day or today()
    return Period(datetime.date(day.year, 1, 1), datetime.date(day.year, 12, 31))


# --- Sales --------------------------------------------------------------------

SALE_VALUE = _product("items__quantity", "items__unit_price")


def confirmed_sales(user):
    """Confirmed sales orders `user` may see (all for Administrators, else their own)."""
    return SalesOrder.objects.visible_to(user).filter(status=SalesOrder.Status.CONFIRMED)


def with_sale_totals(orders):
    """Annotate sales orders with order_total (from line snapshots) and item_count."""
    return orders.annotate(order_total=_money(Sum(SALE_VALUE)), item_count=Count("items"))


@dataclass(frozen=True)
class SalesSummary:
    count: int
    value: Decimal


def sales_summaries(user, periods):
    """
    {name: SalesSummary} for each named Period of confirmation dates, in ONE
    query over the confirmed sales `user` may see. Counts are distinct
    orders; values sum the line snapshots.
    """
    aggregates = {}
    for name, period in periods.items():
        in_period = period.as_datetime_filter("confirmed_at")
        aggregates[f"{name}__count"] = Count("pk", filter=in_period, distinct=True)
        aggregates[f"{name}__value"] = _money(Sum(SALE_VALUE, filter=in_period))
    row = confirmed_sales(user).order_by().aggregate(**aggregates)
    return {name: SalesSummary(row[f"{name}__count"], row[f"{name}__value"]) for name in periods}


def recent_sales(user, limit=5):
    """Latest sales orders of any status `user` may see, newest first, with totals."""
    return list(with_sale_totals(SalesOrder.objects.visible_to(user))
                .select_related("customer", "created_by")
                .order_by("-created_at", "-pk")[:limit])


# --- Purchasing ---------------------------------------------------------------

ORDERED_VALUE = _product("items__quantity_ordered", "items__unit_cost")
RECEIVED_VALUE = _product("items__quantity_received", "items__unit_cost")
NOT_DRAFT = ~Q(status=PurchaseOrder.Status.DRAFT)


def with_purchase_totals(orders):
    """Annotate purchase orders with ordered_value and received_value (0 for drafts)."""
    return orders.annotate(
        ordered_value=_money(Sum(ORDERED_VALUE)),
        received_value=_money(Sum(RECEIVED_VALUE, filter=NOT_DRAFT)),
    )


@dataclass(frozen=True)
class PurchaseSummary:
    count: int
    ordered_value: Decimal
    received_value: Decimal

    @property
    def outstanding_value(self):
        return self.ordered_value - self.received_value


def purchase_summary(orders):
    """Totals for a (filtered, unannotated) PurchaseOrder queryset, in one query."""
    lines = PurchaseOrderItem.objects.filter(purchase_order__in=orders.values("pk"))
    row = lines.aggregate(
        ordered=_money(Sum(_product("quantity_ordered", "unit_cost"))),
        received=_money(Sum(_product("quantity_received", "unit_cost"),
                            filter=~Q(purchase_order__status=PurchaseOrder.Status.DRAFT))),
    )
    return PurchaseSummary(orders.count(), row["ordered"], row["received"])


def recent_purchase_orders(limit=5):
    return list(with_purchase_totals(PurchaseOrder.objects.select_related("supplier"))
                .order_by("-created_at", "-pk")[:limit])


# --- Stock --------------------------------------------------------------------


def active_stock():
    """Active products annotated with stock_quantity and stock_status."""
    return with_stock_status(Product.objects.active().select_related("category"))


@dataclass(frozen=True)
class StockSummary:
    products: int
    units: int
    in_stock: int
    low_stock: int
    out_of_stock: int


def stock_summary(products=None):
    """Counts per status and total units, in one query (default: all active products)."""
    products = active_stock() if products is None else products
    row = products.order_by().aggregate(
        products=Count("pk"),
        units=Coalesce(Sum("stock_quantity"), Value(0)),
        in_stock=Count("pk", filter=Q(stock_status=StockStatus.IN_STOCK)),
        low_stock=Count("pk", filter=Q(stock_status=StockStatus.LOW_STOCK)),
        out_of_stock=Count("pk", filter=Q(stock_status=StockStatus.OUT_OF_STOCK)),
    )
    return StockSummary(**row)


ATTENTION_STATUSES = (StockStatus.OUT_OF_STOCK, StockStatus.LOW_STOCK)


def products_needing_attention(limit=10):
    """Out-of-stock then low-stock active products, lowest quantity first."""
    return list(active_stock().filter(stock_status__in=ATTENTION_STATUSES)
                .order_by("stock_quantity", "name", "pk")[:limit])
