from decimal import Decimal

from apps.parties.models import Supplier
from apps.products.tests.factories import make_category, make_product
from apps.purchasing.models import PurchaseOrder, PurchaseOrderItem
from apps.purchasing.services import submit_purchase_order


def make_supplier(name="Acme Supplies", **extra):
    return Supplier.objects.create(name=name, **extra)


def make_order(user, supplier=None, lines=(), submit=False, **extra):
    """
    lines: iterable of (product, quantity_ordered[, unit_cost]).
    unit_cost defaults to the product's cost_price (the snapshot rule).
    """
    order = PurchaseOrder.objects.create(
        supplier=supplier or make_supplier(), created_by=user, **extra
    )
    for line in lines:
        product, quantity = line[0], line[1]
        unit_cost = line[2] if len(line) > 2 else product.cost_price
        PurchaseOrderItem.objects.create(
            purchase_order=order, product=product, quantity_ordered=quantity,
            unit_cost=Decimal(unit_cost),
        )
    if submit:
        submit_purchase_order(order, user)
        order.refresh_from_db()
    return order


__all__ = ["make_category", "make_order", "make_product", "make_supplier"]
