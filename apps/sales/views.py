"""
Sales order screens. Permissions (granted in apps/accounts/constants.py):

                               Administrator   Sales Employee
    view_salesorder             yes             yes (own orders only)
    add_salesorder              yes             yes
    change_salesorder           yes             yes (own drafts only)
    confirm_salesorder          yes             yes (own drafts only)
    cancel_salesorder           yes             no  (confirmed sales)
    view_all_salesorders        yes             no

Every view checks login, then the permission (403), then ownership: orders
a user can't see are 404, so their existence isn't revealed. State changes
are POST only and go through apps.sales.services, which re-check all of it.
"""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.inventory.models import StockMovement
from apps.inventory.services import stock_levels

from .forms import CancelForm, SalesItemFormSet, SalesOrderForm
from .models import VIEW_ALL_PERMISSION, SalesOrder
from .services import can_cancel, cancel_sales_order, confirm_sales_order

PER_PAGE = 20

MONEY_OUTPUT = DecimalField(max_digits=14, decimal_places=2)


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _orders(user):
    line_total = ExpressionWrapper(F("items__quantity") * F("items__unit_price"),
                                   output_field=MONEY_OUTPUT)
    return (SalesOrder.objects.visible_to(user)
            .select_related("customer", "created_by")
            .annotate(item_count=Count("items"),
                      order_total=Coalesce(Sum(line_total), Value(Decimal("0.00")),
                                           output_field=MONEY_OUTPUT))
            .order_by("-order_date", "-pk"))


@login_required
@permission_required("sales.view_salesorder", raise_exception=True)
def sales_order_list(request):
    orders = _orders(request.user)

    query = request.GET.get("q", "").strip()
    if query:
        condition = Q(customer__name__icontains=query)
        if "walk" in query.lower():
            condition |= Q(customer__isnull=True)
        number = _parse_int(query.upper().removeprefix("SO-"))
        if number is not None:
            condition |= Q(pk=number)
        orders = orders.filter(condition)

    status = request.GET.get("status", "")
    if status in SalesOrder.Status.values:
        orders = orders.filter(status=status)
    else:
        status = ""

    sees_all = request.user.has_perm(VIEW_ALL_PERMISSION)
    mine = sees_all and request.GET.get("mine") == "1"
    if mine:
        orders = orders.filter(created_by=request.user)

    page = Paginator(orders, PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "sales/order_list.html", {
        "page": page, "query": query, "status": status, "mine": mine, "sees_all": sees_all,
        "statuses": SalesOrder.Status.choices,
    })


def _visible_order(request, pk, **lock):
    qs = SalesOrder.objects.visible_to(request.user).select_related("customer", "created_by")
    if lock:
        qs = qs.select_for_update(of=("self",))
    return get_object_or_404(qs, pk=pk)


@login_required
@permission_required("sales.view_salesorder", raise_exception=True)
def sales_order_detail(request, pk):
    order = _visible_order(request, pk)
    items = list(order.items.select_related("product"))
    stock = stock_levels([i.product_id for i in items]) if order.is_draft else {}
    for item in items:
        item.available = stock.get(item.product_id)
        item.short = item.available is not None and item.available < item.quantity
    movements = (StockMovement.objects.filter(sales_order_item__sales_order=order)
                 .select_related("product", "created_by").order_by("created_at", "pk"))
    user = request.user
    return render(request, "sales/order_detail.html", {
        "order": order,
        "items": items,
        "total": sum((i.line_total for i in items), Decimal("0.00")),
        "movements": movements,
        "can_edit": order.is_draft and user.has_perm("sales.change_salesorder"),
        "can_confirm": order.is_draft and user.has_perm("sales.confirm_salesorder"),
        "can_cancel": can_cancel(order, user),
        "cancel_form": CancelForm(),
    })


def _render_form(request, form, formset, order=None):
    return render(request, "sales/order_form.html", {"form": form, "formset": formset, "order": order})


@login_required
@permission_required("sales.add_salesorder", raise_exception=True)
def sales_order_create(request):
    order = SalesOrder(created_by=request.user)
    form = SalesOrderForm(request.POST or None, instance=order, user=request.user)
    formset = SalesItemFormSet(request.POST or None, instance=order, prefix="items")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            order = form.save()
            formset.instance = order
            formset.save()
        messages.success(request, f"Draft sales order {order.number} created.")
        return redirect("sales:sales_order_detail", pk=order.pk)
    return _render_form(request, form, formset)


@login_required
@permission_required("sales.change_salesorder", raise_exception=True)
def sales_order_edit(request, pk):
    with transaction.atomic():
        # Lock so the draft can't be confirmed while this edit is saved.
        order = _visible_order(request, pk, lock=True)
        if not order.is_draft:
            messages.error(request, f"{order.number} is {order.get_status_display().lower()} "
                                    "and can no longer be edited.")
            return redirect("sales:sales_order_detail", pk=order.pk)
        form = SalesOrderForm(request.POST or None, instance=order, user=request.user)
        formset = SalesItemFormSet(request.POST or None, instance=order, prefix="items")
        if request.method == "POST" and form.is_valid() and formset.is_valid():
            form.save()
            formset.save()
            messages.success(request, f"Draft sales order {order.number} updated.")
            return redirect("sales:sales_order_detail", pk=order.pk)
    return _render_form(request, form, formset, order)


@login_required
@permission_required("sales.confirm_salesorder", raise_exception=True)
@require_POST
def sales_order_confirm(request, pk):
    order = _visible_order(request, pk)
    try:
        confirm_sales_order(order, request.user)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, f"{order.number} confirmed. Stock has been deducted.")
    return redirect("sales:sales_order_detail", pk=order.pk)


@login_required
@permission_required("sales.view_salesorder", raise_exception=True)
@require_POST
def sales_order_cancel(request, pk):
    order = _visible_order(request, pk)
    if not can_cancel(order, request.user) and order.status != SalesOrder.Status.CANCELLED:
        raise PermissionDenied
    form = CancelForm(request.POST)
    reason = form.cleaned_data["reason"].strip() if form.is_valid() else ""
    was_confirmed = order.is_confirmed
    try:
        cancel_sales_order(order, request.user, reason=reason)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        suffix = " Stock has been restored." if was_confirmed else ""
        messages.success(request, f"{order.number} cancelled.{suffix}")
    return redirect("sales:sales_order_detail", pk=order.pk)
