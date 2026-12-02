"""
Shared filtering for stock lists (the /inventory/ screen and the
Administrator inventory report). Read-only; never changes stock.
"""

from dataclasses import dataclass

from django.db.models import Q

from apps.products.models import Category

from .services import StockStatus

MAX_ID = 2**63 - 1  # largest bigint primary key; anything else can't match and is ignored


@dataclass(frozen=True)
class StockFilters:
    query: str = ""
    category_id: int | None = None
    status: str = ""

    @property
    def active(self):
        return bool(self.query or self.category_id or self.status)


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def filter_stock_products(products, params):
    """
    Apply `q` (name or SKU), `category` (id) and `status` (a StockStatus
    value) from a GET QueryDict to a queryset annotated by
    services.with_stock_status(). Invalid values are ignored rather than
    raising. Returns (queryset, StockFilters).
    """
    query = params.get("q", "").strip()[:100]
    if query:
        products = products.filter(Q(name__icontains=query) | Q(sku__icontains=query))

    category_id = _parse_int(params.get("category"))
    if category_id is not None and 0 < category_id <= MAX_ID:
        products = products.filter(category_id=category_id)
    else:
        category_id = None

    status = params.get("status", "")
    if status in StockStatus.values:
        products = products.filter(stock_status=status)
    else:
        status = ""

    return products, StockFilters(query=query, category_id=category_id, status=status)


def stock_categories():
    """Categories that have active products (incl. legacy ones in inactive categories)."""
    return Category.objects.filter(products__is_active=True).distinct().order_by("name")
