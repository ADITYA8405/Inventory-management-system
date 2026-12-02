"""
Product and category screens.

Authorization uses Django model permissions (granted to the role groups in
apps/accounts/constants.py):

    view_*   browse            (Administrator, Sales Employee)
    add_*    create            (Administrator)
    change_* edit/deactivate   (Administrator) - also unlocks inactive records

Every view checks login first (anonymous -> login page), then the
permission (authenticated but not allowed -> 403).

Cost prices are shown only to users who can change products
(Administrators); Sales Employees see selling prices only.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.inventory.services import with_stock_quantity

from .forms import CategoryForm, ProductForm
from .models import Category, Product

PRODUCTS_PER_PAGE = 20


def _visible_products(user):
    # stock_quantity: units on hand (read-only display; 0 before any receipt).
    qs = with_stock_quantity(Product.objects.select_related("category"))
    if not user.has_perm("products.change_product"):
        qs = qs.active()
    return qs


def _visible_categories(user):
    qs = Category.objects.all()
    if not user.has_perm("products.change_category"):
        qs = qs.filter(is_active=True)
    return qs


def can_view_cost_price(user):
    """Cost prices are commercially sensitive: Administrators only."""
    return user.has_perm("products.change_product")


def _save_atomically(form):
    """
    Validate and save in one transaction, so the row locks the models take
    while validating (category active / has active products) are held until
    the save commits. Returns the saved object, or None if invalid.
    """
    with transaction.atomic():
        return form.save() if form.is_valid() else None


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --- Products ----------------------------------------------------------------


@login_required
@permission_required("products.view_product", raise_exception=True)
def product_list(request):
    products = _visible_products(request.user)
    can_see_inactive = request.user.has_perm("products.change_product")

    query = request.GET.get("q", "").strip()
    if query:
        products = products.filter(Q(name__icontains=query) | Q(sku__icontains=query))

    category_id = _parse_int(request.GET.get("category"))
    if category_id:
        products = products.filter(category_id=category_id)

    status = request.GET.get("status", "") if can_see_inactive else ""
    if status == "active":
        products = products.filter(is_active=True)
    elif status == "inactive":
        products = products.filter(is_active=False)

    page = Paginator(products, PRODUCTS_PER_PAGE).get_page(request.GET.get("page"))
    return render(
        request,
        "products/product_list.html",
        {
            "page": page,
            "query": query,
            "category_id": category_id,
            "status": status,
            "categories": _visible_categories(request.user),
            "can_see_inactive": can_see_inactive,
            "show_cost_price": can_view_cost_price(request.user),
        },
    )


@login_required
@permission_required("products.view_product", raise_exception=True)
def product_detail(request, pk):
    # Hidden (inactive) products 404 for users who can't see them, so their
    # existence isn't revealed.
    product = get_object_or_404(_visible_products(request.user), pk=pk)
    return render(
        request,
        "products/product_detail.html",
        {"product": product, "show_cost_price": can_view_cost_price(request.user)},
    )


@login_required
@permission_required("products.add_product", raise_exception=True)
def product_create(request):
    form = ProductForm(request.POST or None)
    if request.method == "POST" and (product := _save_atomically(form)):
        messages.success(request, f"Product “{product}” created.")
        return redirect("products:product_detail", pk=product.pk)
    return render(request, "products/product_form.html", {"form": form})


@login_required
@permission_required("products.change_product", raise_exception=True)
def product_edit(request, pk):
    product = get_object_or_404(Product, pk=pk)
    form = ProductForm(request.POST or None, instance=product)
    if request.method == "POST" and _save_atomically(form):
        messages.success(request, f"Product “{product}” updated.")
        return redirect("products:product_detail", pk=product.pk)
    return render(request, "products/product_form.html", {"form": form, "product": product})


@login_required
@permission_required("products.change_product", raise_exception=True)
@require_POST
def product_deactivate(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if product.is_active:
        product.is_active = False
        product.save(update_fields=["is_active", "updated_at"])
        messages.success(request, f"Product “{product}” deactivated.")
    return redirect("products:product_detail", pk=product.pk)


# --- Categories --------------------------------------------------------------


@login_required
@permission_required("products.view_category", raise_exception=True)
def category_list(request):
    categories = _visible_categories(request.user).annotate(
        active_product_count=Count("products", filter=Q(products__is_active=True))
    )
    return render(request, "products/category_list.html", {"categories": categories})


@login_required
@permission_required("products.add_category", raise_exception=True)
def category_create(request):
    form = CategoryForm(request.POST or None)
    if request.method == "POST" and (category := _save_atomically(form)):
        messages.success(request, f"Category “{category}” created.")
        return redirect("products:category_list")
    return render(request, "products/category_form.html", {"form": form})


@login_required
@permission_required("products.change_category", raise_exception=True)
def category_edit(request, pk):
    category = get_object_or_404(Category, pk=pk)
    form = CategoryForm(request.POST or None, instance=category)
    if request.method == "POST" and _save_atomically(form):
        messages.success(request, f"Category “{category}” updated.")
        return redirect("products:category_list")
    return render(request, "products/category_form.html", {"form": form, "category": category})


@login_required
@permission_required("products.change_category", raise_exception=True)
@require_POST
def category_deactivate(request, pk):
    category = get_object_or_404(Category, pk=pk)
    try:
        if category.deactivate():
            messages.success(request, f"Category “{category}” deactivated.")
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    return redirect("products:category_list")
