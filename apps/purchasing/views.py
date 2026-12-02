"""
Purchase order screens. Administrator only, via model permissions granted
in apps/accounts/constants.py:

    view_purchaseorder      list, detail, receiving history
    add_purchaseorder       create drafts
    change_purchaseorder    edit drafts, submit
    receive_purchaseorder   receive goods (custom permission)

Every view checks login first (anonymous -> login page), then the
permission (authenticated but not allowed -> 403). State changes are POST
only and go through apps.purchasing.services.
"""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.inventory.models import StockMovement

from .forms import ItemFormSet, PurchaseOrderForm, ReceiveForm
from .models import PurchaseOrder
from .services import receive_purchase_order, submit_purchase_order

PER_PAGE = 20

MONEY_OUTPUT = DecimalField(max_digits=14, decimal_places=2)


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _orders():
    line_total = ExpressionWrapper(
        F("items__quantity_ordered") * F("items__unit_cost"), output_field=MONEY_OUTPUT
    )
    return PurchaseOrder.objects.select_related("supplier", "created_by").annotate(
        item_count=Count("items"),
        order_total=Coalesce(Sum(line_total), Value(Decimal("0.00")), output_field=MONEY_OUTPUT),
    ).order_by("-order_date", "-pk")  # explicit: default ordering is dropped with GROUP BY


@login_required
@permission_required("purchasing.view_purchaseorder", raise_exception=True)
def purchase_order_list(request):
    orders = _orders()

    query = request.GET.get("q", "").strip()
    if query:
        condition = Q(supplier__name__icontains=query)
        number = _parse_int(query.upper().removeprefix("PO-"))
        if number is not None:
            condition |= Q(pk=number)
        orders = orders.filter(condition)

    status = request.GET.get("status", "")
    if status in PurchaseOrder.Status.values:
        orders = orders.filter(status=status)
    else:
        status = ""

    page = Paginator(orders, PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "purchasing/order_list.html", {
        "page": page, "query": query, "status": status,
        "statuses": PurchaseOrder.Status.choices,
    })


@login_required
@permission_required("purchasing.view_purchaseorder", raise_exception=True)
def purchase_order_detail(request, pk):
    order = get_object_or_404(PurchaseOrder.objects.select_related("supplier", "created_by"), pk=pk)
    items = list(order.items.select_related("product"))
    movements = (StockMovement.objects.filter(purchase_order_item__purchase_order=order)
                 .select_related("product", "created_by").order_by("created_at", "pk"))
    return render(request, "purchasing/order_detail.html", {
        "order": order,
        "items": items,
        "total": sum((i.line_total for i in items), Decimal("0.00")),
        "movements": movements,
    })


def _render_form(request, form, formset, order=None):
    return render(request, "purchasing/order_form.html",
                  {"form": form, "formset": formset, "order": order})


@login_required
@permission_required("purchasing.add_purchaseorder", raise_exception=True)
def purchase_order_create(request):
    order = PurchaseOrder(created_by=request.user)
    form = PurchaseOrderForm(request.POST or None, instance=order)
    formset = ItemFormSet(request.POST or None, instance=order, prefix="items")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        with transaction.atomic():
            order = form.save()
            formset.instance = order
            formset.save()
        messages.success(request, f"Draft purchase order {order.number} created.")
        return redirect("purchasing:purchase_order_detail", pk=order.pk)
    return _render_form(request, form, formset)


@login_required
@permission_required("purchasing.change_purchaseorder", raise_exception=True)
def purchase_order_edit(request, pk):
    with transaction.atomic():
        # Lock the order so it can't be submitted while this edit is saved.
        order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=pk)
        if not order.is_draft:
            messages.error(request, f"{order.number} is {order.get_status_display().lower()} "
                                    "and can no longer be edited.")
            return redirect("purchasing:purchase_order_detail", pk=order.pk)
        form = PurchaseOrderForm(request.POST or None, instance=order)
        formset = ItemFormSet(request.POST or None, instance=order, prefix="items")
        if request.method == "POST" and form.is_valid() and formset.is_valid():
            form.save()
            formset.save()
            messages.success(request, f"Draft purchase order {order.number} updated.")
            return redirect("purchasing:purchase_order_detail", pk=order.pk)
    return _render_form(request, form, formset, order)


@login_required
@permission_required("purchasing.change_purchaseorder", raise_exception=True)
@require_POST
def purchase_order_submit(request, pk):
    order = get_object_or_404(PurchaseOrder, pk=pk)
    try:
        submit_purchase_order(order, request.user)
    except ValidationError as error:
        for message in error.messages:
            messages.error(request, message)
    else:
        messages.success(request, f"{order.number} submitted to the supplier.")
    return redirect("purchasing:purchase_order_detail", pk=order.pk)


@login_required
@permission_required("purchasing.receive_purchaseorder", raise_exception=True)
def purchase_order_receive(request, pk):
    order = get_object_or_404(PurchaseOrder.objects.select_related("supplier"), pk=pk)
    if not order.is_receivable:
        messages.error(request, f"Goods can't be received against a "
                                f"{order.get_status_display().lower()} purchase order.")
        return redirect("purchasing:purchase_order_detail", pk=order.pk)

    form = ReceiveForm(request.POST or None, order=order)
    if request.method == "POST" and form.is_valid():
        try:
            movements = receive_purchase_order(
                order, form.quantities(), request.user, notes=form.cleaned_data["notes"].strip()
            )
        except ValidationError as error:
            # e.g. another receipt for this order was saved first; re-validated under lock.
            for message in error.messages:
                form.add_error(None, message)
        else:
            units = sum(m.quantity for m in movements)
            messages.success(request, f"Received {units} unit{'s' if units != 1 else ''} "
                                      f"against {order.number}.")
            return redirect("purchasing:purchase_order_detail", pk=order.pk)
    return render(request, "purchasing/order_receive.html", {"order": order, "form": form})
