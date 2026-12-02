"""
Inventory screens: current stock, per-product stock detail, the stock
ledger and Administrator stock adjustments.

Access (permissions granted in apps/accounts/constants.py):

                                        Administrator   Sales Employee
    products.view_product               yes             yes   stock list and detail (active products)
    products.change_product             yes             no    also inactive products' detail
    inventory.view_stockmovement        yes             no    movement history (stock ledger)
    inventory.adjust_stockbalance       yes             no    stock adjustments

Viewing stock levels uses products.view_product, the permission that
already shows stock on the product pages, so Sales Employees need no
inventory permissions at all. The ledger is queried and rendered only for
users with view_stockmovement; adjustments go through
apps.inventory.services.adjust_stock(), which checks the permission again.
Cost prices are never shown here.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render

from apps.products.models import Product

from .filters import filter_stock_products, stock_categories
from .forms import StockAdjustmentForm
from .models import StockMovement
from .services import ADJUST_PERMISSION, Adjustment, StockStatus, adjust_stock, with_stock_status

VIEW_STOCK_PERMISSION = "products.view_product"
VIEW_LEDGER_PERMISSION = "inventory.view_stockmovement"
VIEW_INACTIVE_PERMISSION = "products.change_product"

PER_PAGE = 20
MOVEMENTS_PER_PAGE = 20


def _stock_products():
    return with_stock_status(Product.objects.select_related("category"))


def _visible_stock_products(user):
    """Detail pages: inactive products only for users who may see them (404 otherwise)."""
    qs = _stock_products()
    if not user.has_perm(VIEW_INACTIVE_PERMISSION):
        qs = qs.active()
    return qs


@login_required
@permission_required(VIEW_STOCK_PERMISSION, raise_exception=True)
def stock_list(request):
    # Every active product, including those never received (no balance row: 0).
    products, filters = filter_stock_products(_stock_products().active().order_by("name", "pk"),
                                              request.GET)
    page = Paginator(products, PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "inventory/stock_list.html", {
        "page": page,
        "query": filters.query,
        "category_id": filters.category_id,
        "status": filters.status,
        "statuses": StockStatus.choices,
        "categories": stock_categories(),
    })


@login_required
@permission_required(VIEW_STOCK_PERMISSION, raise_exception=True)
def stock_detail(request, pk):
    product = get_object_or_404(_visible_stock_products(request.user), pk=pk)
    context = {"product": product, "show_ledger": request.user.has_perm(VIEW_LEDGER_PERMISSION)}
    if context["show_ledger"]:
        movements = (StockMovement.objects.filter(product=product)
                     .select_related("created_by", "purchase_order_item__purchase_order",
                                     "sales_order_item__sales_order")
                     .order_by("-created_at", "-pk"))
        context["movements"] = Paginator(movements, MOVEMENTS_PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "inventory/stock_detail.html", context)


@login_required
@permission_required(ADJUST_PERMISSION, raise_exception=True)
def stock_adjust(request, pk):
    product = get_object_or_404(_stock_products(), pk=pk)
    form = StockAdjustmentForm(request.POST or None,
                               initial={"direction": Adjustment.INCREASE,
                                        "expected_quantity": product.stock_quantity})
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            result = adjust_stock(product=product, direction=data["direction"],
                                  quantity=data["quantity"], reason=data["reason"],
                                  user=request.user, expected_quantity=data["expected_quantity"])
        except ValidationError as error:
            for message in error.messages:
                form.add_error(None, message)
            # Show the latest figure and base the next attempt on it.
            product = get_object_or_404(_stock_products(), pk=pk)
            form.data = form.data.copy()
            form.data["expected_quantity"] = product.stock_quantity
        else:
            verb = "increased" if data["direction"] == Adjustment.INCREASE else "decreased"
            messages.success(
                request,
                f"Stock for “{product.name}” {verb} by {data['quantity']}: "
                f"{result.quantity_before} → {result.quantity_after}.",
            )
            return redirect("inventory:stock_detail", pk=product.pk)
    return render(request, "inventory/stock_adjust.html", {"product": product, "form": form})
