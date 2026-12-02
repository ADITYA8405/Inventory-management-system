"""
Dashboard (the authenticated landing page) and reports.

Access reuses the existing model permissions (apps/accounts/constants.py);
no new permissions are needed:

                                    Administrator   Sales Employee
    dashboard                       login           login     (sections by permission below)
    sales figures / sales report    all sales       own sales only   sales.view_salesorder,
                                                                     scoped by SalesOrder.visible_to()
    stock cards, attention list     yes             yes       products.view_product
    recent purchase orders          yes             no        purchasing.view_purchaseorder
    purchase report                 yes             no (403)  purchasing.view_purchaseorder
    inventory report                yes             no (403)  inventory.view_stockbalance

Sales scoping happens in the queryset (services.confirmed_sales /
visible_to), not only in templates, so a Sales Employee's request can never
aggregate other employees' sales. Reports are GET-only and every filter is
validated (invalid values are ignored or reported, never passed to a query).
Cost prices appear only in the purchase report, which is Administrator-only.
"""

import datetime

from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db.models import Case, IntegerField, Value, When
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from apps.accounts.permissions import get_role_names
from apps.inventory.filters import filter_stock_products, stock_categories
from apps.inventory.services import StockStatus
from apps.purchasing.models import PurchaseOrder
from apps.sales.models import VIEW_ALL_PERMISSION

from . import services
from .forms import DateRangeForm

PER_PAGE = 20

SALES_PERMISSION = "sales.view_salesorder"
STOCK_PERMISSION = "products.view_product"
PURCHASING_PERMISSION = "purchasing.view_purchaseorder"
INVENTORY_REPORT_PERMISSION = "inventory.view_stockbalance"


@login_required
@require_GET
def dashboard(request):
    user = request.user
    today = services.today()
    context = {"role_names": get_role_names(user), "today": today,
               "time_zone": timezone.get_current_timezone_name()}

    if user.has_perm(SALES_PERMISSION):
        context["sales_scope_all"] = user.has_perm(VIEW_ALL_PERMISSION)
        context["sales"] = services.sales_summaries(user, {
            "today": services.day_period(today),
            "month": services.month_period(today),
        })
        context["recent_sales"] = services.recent_sales(user)

    if user.has_perm(STOCK_PERMISSION):
        context["stock"] = services.stock_summary()
        context["attention"] = services.products_needing_attention()

    if user.has_perm(PURCHASING_PERMISSION):
        context["recent_purchases"] = services.recent_purchase_orders()

    return render(request, "dashboard/dashboard.html", context)


def _date_presets(today):
    last_month = services.month_period(today.replace(day=1) - datetime.timedelta(days=1))
    return [(label, period.start.isoformat(), period.end.isoformat()) for label, period in (
        ("Today", services.day_period(today)),
        ("This month", services.month_period(today)),
        ("Last month", last_month),
        ("This year", services.year_period(today)),
    )]


def _page(request, queryset):
    return Paginator(queryset, PER_PAGE).get_page(request.GET.get("page"))


@login_required
@permission_required(SALES_PERMISSION, raise_exception=True)
@require_GET
def sales_report(request):
    # Dated by confirmation (confirmed_at, in local time), not the order date.
    form = DateRangeForm(request.GET, date_label="Confirmation date")
    period = form.period
    orders = services.confirmed_sales(request.user).filter(period.as_datetime_filter("confirmed_at"))
    summary = services.sales_summaries(request.user, {"period": period})["period"]
    rows = (services.with_sale_totals(orders).select_related("customer", "created_by")
            .order_by("-confirmed_at", "-pk"))
    return render(request, "dashboard/sales_report.html", {
        "form": form, "period": period, "presets": _date_presets(services.today()),
        "summary": summary, "page": _page(request, rows),
        "sales_scope_all": request.user.has_perm(VIEW_ALL_PERMISSION),
        "time_zone": timezone.get_current_timezone_name(),
    })


PURCHASE_STATUS_CHOICES = [("", "All except drafts"), *PurchaseOrder.Status.choices]


@login_required
@permission_required(PURCHASING_PERMISSION, raise_exception=True)
@require_GET
def purchase_report(request):
    form = DateRangeForm(request.GET, date_label="Order date")
    period = form.period
    orders = PurchaseOrder.objects.filter(period.as_filter("order_date"))
    status = request.GET.get("status", "")
    if status in PurchaseOrder.Status.values:
        orders = orders.filter(status=status)
    else:
        status = ""
        orders = orders.exclude(status=PurchaseOrder.Status.DRAFT)

    rows = (services.with_purchase_totals(orders).select_related("supplier")
            .order_by("-order_date", "-pk"))
    return render(request, "dashboard/purchase_report.html", {
        "form": form, "period": period, "presets": _date_presets(services.today()),
        "status": status, "statuses": PURCHASE_STATUS_CHOICES,
        "summary": services.purchase_summary(orders), "page": _page(request, rows),
    })


# Out of stock first, then low stock, then the rest.
SEVERITY = Case(
    When(stock_status=StockStatus.OUT_OF_STOCK, then=Value(0)),
    When(stock_status=StockStatus.LOW_STOCK, then=Value(1)),
    default=Value(2), output_field=IntegerField(),
)


@login_required
@permission_required(INVENTORY_REPORT_PERMISSION, raise_exception=True)
@require_GET
def inventory_report(request):
    products, filters = filter_stock_products(services.active_stock(), request.GET)
    rows = products.order_by(SEVERITY, "stock_quantity", "name", "pk")
    return render(request, "dashboard/inventory_report.html", {
        "filters": filters, "statuses": StockStatus.choices, "categories": stock_categories(),
        "summary": services.stock_summary(products), "page": _page(request, rows),
    })
