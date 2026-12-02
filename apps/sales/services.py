"""
Sales order state changes. Views and tests call these; nothing else may
change a sales order's status or move stock for a sale.

Each function checks the acting user's permission and ownership itself (not
only the view), then locks rows in the project-wide order:

    sales order -> its lines -> products (ascending pk) -> stock balances

and re-validates everything under those locks. So two requests for the same
order run one after the other (the second sees the first's result), and two
orders competing for the same stock can't both take it. Stock changes go
through apps.inventory.services; database constraints allow at most one
SALE and one SALE_CANCELLATION movement per line.
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.inventory.models import StockMovement
from apps.inventory.services import lock_products, locked_stock_levels, stock_in, stock_out

from .models import SalesOrder

CONFIRM_PERMISSION = "sales.confirm_salesorder"
CANCEL_PERMISSION = "sales.cancel_salesorder"
CHANGE_PERMISSION = "sales.change_salesorder"


def _lock_order(order, user):
    """Lock the order row; 'not found' for users who can't see it."""
    try:
        return (SalesOrder.objects.visible_to(user).select_for_update(of=("self",))
                .select_related("customer").get(pk=order.pk))
    except SalesOrder.DoesNotExist:
        raise PermissionDenied("You can't act on this sales order.") from None


def _lock_items(order):
    return list(order.items.select_related("product").select_for_update(of=("self",)).order_by("pk"))


def confirm_sales_order(order, user):
    """
    Draft -> Confirmed. Requires at least one line, an active customer (or a
    walk-in), only active products and enough stock for every line. Deducts
    stock and records one SALE movement per line, all or nothing.
    """
    if not user.has_perm(CONFIRM_PERMISSION):
        raise PermissionDenied("You can't confirm sales orders.")
    with transaction.atomic():
        order = _lock_order(order, user)
        if not order.is_draft:
            raise ValidationError("Only draft sales orders can be confirmed.", code="not_draft")
        items = _lock_items(order)
        products = lock_products([item.product_id for item in items])
        stock = locked_stock_levels(list(products))

        errors = []
        if not items:
            errors.append(ValidationError("Add at least one item before confirming.", code="no_items"))
        if order.customer_id and not order.customer.is_active:
            errors.append(ValidationError(
                "Customer “%(customer)s” is inactive. Choose an active customer or a walk-in sale.",
                code="customer_inactive", params={"customer": order.customer}))
        for item in items:
            product = products[item.product_id]  # fresh, locked row
            if not product.is_active:
                errors.append(ValidationError(
                    "%(product)s is inactive and can't be sold. Remove it from the order.",
                    code="product_inactive", params={"product": product}))
            elif stock[product.pk] < item.quantity:
                errors.append(ValidationError(
                    "%(product)s: only %(available)d in stock; %(requested)d needed.",
                    code="insufficient_stock",
                    params={"product": product, "available": stock[product.pk],
                            "requested": item.quantity}))
        if errors:
            raise ValidationError(errors)

        for item in sorted(items, key=lambda i: i.product_id):
            stock_out(product=products[item.product_id], quantity=item.quantity,
                      movement_type=StockMovement.Type.SALE, created_by=user,
                      sales_order_item=item, notes=order.number)

        order.transition_to(SalesOrder.Status.CONFIRMED)
        order.confirmed_at, order.confirmed_by = timezone.now(), user
        order.save(update_fields=["status", "confirmed_at", "confirmed_by", "updated_at"])
    return order


def can_cancel(order, user):
    """Whether `user` may cancel `order` in its current status (for showing buttons)."""
    if order.is_draft:
        return user.has_perm(CHANGE_PERMISSION)
    if order.is_confirmed:
        return user.has_perm(CANCEL_PERMISSION)
    return False


def cancel_sales_order(order, user, reason=""):
    """
    Draft -> Cancelled (discard; stock untouched), by anyone who can edit the
    draft. Confirmed -> Cancelled, Administrators only (cancel_salesorder):
    restores each line's stock with one SALE_CANCELLATION movement.
    """
    with transaction.atomic():
        order = _lock_order(order, user)
        if order.status == SalesOrder.Status.CANCELLED:
            raise ValidationError("This sales order is already cancelled.", code="already_cancelled")
        if not can_cancel(order, user):
            raise PermissionDenied("You can't cancel this sales order.")

        if order.is_confirmed:
            items = _lock_items(order)
            products = lock_products([item.product_id for item in items])
            for item in sorted(items, key=lambda i: i.product_id):
                stock_in(product=products[item.product_id], quantity=item.quantity,
                         movement_type=StockMovement.Type.SALE_CANCELLATION, created_by=user,
                         sales_order_item=item,
                         notes=f"{order.number} cancelled" + (f": {reason}" if reason else ""))

        order.transition_to(SalesOrder.Status.CANCELLED)
        order.cancelled_at, order.cancelled_by = timezone.now(), user
        order.save(update_fields=["status", "cancelled_at", "cancelled_by", "updated_at"])
    return order
