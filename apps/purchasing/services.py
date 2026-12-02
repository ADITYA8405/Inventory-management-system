"""
Purchase order state changes. Views and tests call these; nothing else may
change an order's status, received quantities or stock.

Each function checks the acting user's permission itself (not only the
view), as the sales and inventory services do:

    submit_purchase_order   purchasing.change_purchaseorder
    receive_purchase_order  purchasing.receive_purchaseorder

Every function locks the purchase order row first (SELECT ... FOR UPDATE)
and re-reads everything it validates under that lock, so concurrent
requests for the same order run one after the other and the second sees
the first one's result. Lock order: order -> items -> products -> balances
(see apps.inventory.services).
"""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.inventory.models import StockMovement
from apps.inventory.services import lock_products, stock_in

from .models import PurchaseOrder

SUBMIT_PERMISSION = "purchasing.change_purchaseorder"
RECEIVE_PERMISSION = "purchasing.receive_purchaseorder"


def _lock_order(order):
    return PurchaseOrder.objects.select_for_update().select_related("supplier").get(pk=order.pk)


def submit_purchase_order(order, user):
    """
    Draft -> Submitted, as `user` (needs change_purchaseorder). Requires at
    least one line, an active supplier and active products. Locks the
    order's details; stock is not changed.
    """
    if not user.has_perm(SUBMIT_PERMISSION):
        raise PermissionDenied("You can't submit purchase orders.")
    with transaction.atomic():
        order = _lock_order(order)
        if not order.is_draft:
            raise ValidationError("Only draft purchase orders can be submitted.", code="not_draft")
        items = list(order.items.select_related("product").select_for_update(of=("self",)))
        errors = []
        if not items:
            errors.append(ValidationError("Add at least one item before submitting.", code="no_items"))
        if not order.supplier.is_active:
            errors.append(ValidationError(
                "Supplier “%(supplier)s” is inactive. Choose an active supplier before submitting.",
                code="supplier_inactive", params={"supplier": order.supplier}))
        for item in items:
            if not item.product.is_active:
                errors.append(ValidationError(
                    "Product “%(product)s” is inactive. Remove it before submitting.",
                    code="product_inactive", params={"product": item.product}))
        if errors:
            raise ValidationError(errors)
        order.transition_to(PurchaseOrder.Status.SUBMITTED)
        order.save(update_fields=["status", "updated_at"])
    return order


def receive_purchase_order(order, quantities, user, notes=""):
    """
    Receive goods. `quantities` maps PurchaseOrderItem pk -> quantity
    received now (int >= 0). In one transaction, for each positive quantity:
    increase the item's quantity_received, increase stock and record a
    PURCHASE_RECEIPT movement for this receipt's quantity; then recalculate
    the order status. Raises ValidationError (and changes nothing) if any
    quantity is invalid. Returns the created movements.

    Deactivated suppliers/products don't block receiving: a submitted order
    is a commitment already made. `user` needs receive_purchaseorder and is
    recorded on the stock movements.
    """
    if not user.has_perm(RECEIVE_PERMISSION):
        raise PermissionDenied("You can't receive goods against purchase orders.")
    with transaction.atomic():
        order = _lock_order(order)
        if not order.is_receivable:
            raise ValidationError(
                "Goods can't be received against a %(status)s purchase order.",
                code="not_receivable", params={"status": order.get_status_display().lower()})

        items = {i.pk: i for i in order.items.select_related("product")
                 .select_for_update(of=("self",)).order_by("pk")}
        errors = []
        receipts = []
        unknown = set(quantities) - set(items)
        if unknown:
            errors.append(ValidationError("Some lines don't belong to this purchase order.",
                                          code="unknown_item"))
        for pk, item in items.items():
            qty = quantities.get(pk, 0)
            if not isinstance(qty, int) or isinstance(qty, bool) or qty < 0:
                errors.append(ValidationError(
                    "%(product)s: quantity must be a whole number of zero or more.",
                    code="invalid_quantity", params={"product": item.product}))
            elif qty and item.is_fully_received:
                errors.append(ValidationError(
                    "%(product)s: this line is already fully received.",
                    code="line_complete", params={"product": item.product}))
            elif qty > item.quantity_remaining:
                errors.append(ValidationError(
                    "%(product)s: only %(remaining)d remaining; can't receive %(qty)d.",
                    code="over_receipt",
                    params={"product": item.product, "remaining": item.quantity_remaining, "qty": qty}))
            elif qty:
                receipts.append((item, qty))
        if not errors and not receipts:
            errors.append(ValidationError("Enter a quantity to receive for at least one item.",
                                          code="nothing_received"))
        if errors:
            raise ValidationError(errors)

        products = lock_products([item.product_id for item, _ in receipts])
        movements = []
        for item, qty in receipts:
            item.quantity_received += qty
            item.save(update_fields=["quantity_received"])
            movements.append(stock_in(
                product=products[item.product_id],
                quantity=qty,
                movement_type=StockMovement.Type.PURCHASE_RECEIPT,
                created_by=user,
                purchase_order_item=item,
                notes=notes,
            ))

        order.transition_to(order.receiving_status())
        order.save(update_fields=["status", "updated_at"])
    return movements
