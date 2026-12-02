"""
The only code that changes stock.

    stock_in()      purchase receipts, sale cancellations (adds stock)
    stock_out()     sales (removes stock; refuses to go below zero)
    adjust_stock()  Administrator stock adjustments (checks permission and
                    reason, then uses stock_in()/stock_out())

Concurrency: callers must already be inside transaction.atomic(). The
product row is locked (SELECT ... FOR NO KEY UPDATE) before its balance is
read or created, so two transactions touching the same product's stock
(including two *first* receipts, when no balance row exists yet to lock)
run one after the other. The OneToOne constraint on StockBalance.product is
the database backstop. FOR NO KEY UPDATE, unlike FOR UPDATE, doesn't block
other transactions inserting rows that merely reference the product.

Lock order, for every caller (purchasing, sales, ...):
    order -> order items -> products (ascending pk) -> stock balances.
Callers that touch several products lock them all up front with
lock_products() so the ascending order holds.
"""

from dataclasses import dataclass

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Case, F, Value, When
from django.db.models.functions import Coalesce

from apps.products.models import Product

from .models import StockBalance, StockMovement


class InsufficientStock(ValidationError):
    def __init__(self, product, requested, available):
        self.product, self.requested, self.available = product, requested, available
        super().__init__(
            "%(product)s: only %(available)d in stock; %(requested)d needed.",
            code="insufficient_stock",
            params={"product": product, "available": available, "requested": requested},
        )


def lock_products(product_ids):
    """Lock product rows in ascending pk order (consistent order avoids deadlocks)."""
    return {
        p.pk: p
        for p in Product.objects.select_for_update(no_key=True).filter(pk__in=product_ids).order_by("pk")
    }


def locked_stock_levels(product_ids):
    """
    {product_id: quantity} for products whose rows this transaction has
    already locked (lock_products). Balances are locked too, in ascending
    product order; products without a balance row count as 0.
    """
    levels = dict.fromkeys(product_ids, 0)
    for product_id, quantity in (StockBalance.objects.select_for_update()
                                 .filter(product_id__in=product_ids).order_by("product_id")
                                 .values_list("product_id", "quantity")):
        levels[product_id] = quantity
    return levels


def stock_levels(product_ids):
    """Unlocked read of current stock, for display only. Never use it to decide a sale."""
    levels = dict.fromkeys(product_ids, 0)
    levels.update(StockBalance.objects.filter(product_id__in=product_ids)
                  .values_list("product_id", "quantity"))
    return levels


def with_stock_quantity(products):
    """Annotate a Product queryset with stock_quantity (0 when no balance yet)."""
    return products.annotate(stock_quantity=Coalesce("stock_balance__quantity", Value(0)))


class StockStatus(models.TextChoices):
    """Derived from quantity and Product.low_stock_threshold; never stored."""

    IN_STOCK = "in_stock", "In stock"
    LOW_STOCK = "low_stock", "Low stock"
    OUT_OF_STOCK = "out_of_stock", "Out of stock"


def with_stock_status(products):
    """
    Annotate a Product queryset with stock_quantity and stock_status:
    out of stock at 0, low stock while 0 < quantity <= low_stock_threshold,
    in stock above it. Products without a balance row count as 0. Computed in
    SQL, so it can be filtered on and needs no extra query per product.
    """
    return with_stock_quantity(products).annotate(
        stock_status=Case(
            When(stock_quantity__lte=0, then=Value(StockStatus.OUT_OF_STOCK)),
            When(stock_quantity__lte=F("low_stock_threshold"), then=Value(StockStatus.LOW_STOCK)),
            default=Value(StockStatus.IN_STOCK),
            output_field=models.CharField(),
        )
    )


def _check_call(movement_type, quantity, allowed_types, direction):
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(f"stock_{direction}() must run inside transaction.atomic().")
    if movement_type not in allowed_types:
        raise ValueError(f"{movement_type!r} is not an {direction}bound movement type.")
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
        raise ValueError("Stock movement quantities must be positive integers.")


def _locked_balance(product, create):
    lock_products([product.pk])  # no wait if this transaction already holds it
    balance = StockBalance.objects.select_for_update().filter(product=product).first()
    if balance is None and create:
        balance = StockBalance.objects.create(product=product, quantity=0)
    return balance


def _record(product, quantity, movement_type, created_by, notes, links):
    return StockMovement.objects.create(
        product=product, movement_type=movement_type, quantity=quantity,
        created_by=created_by, notes=notes, **links,
    )


def stock_in(*, product, quantity, movement_type, created_by, purchase_order_item=None,
             sales_order_item=None, notes=""):
    """Add `quantity` units of `product` to stock and record the movement. Returns it."""
    _check_call(movement_type, quantity, StockMovement.INBOUND_TYPES, "in")
    balance = _locked_balance(product, create=True)
    balance.quantity += quantity
    balance.save(update_fields=["quantity", "updated_at"])
    return _record(product, quantity, movement_type, created_by, notes,
                   {"purchase_order_item": purchase_order_item, "sales_order_item": sales_order_item})


def stock_out(*, product, quantity, movement_type, created_by, sales_order_item=None, notes=""):
    """
    Remove `quantity` units of `product` from stock and record the movement.
    Raises InsufficientStock (changing nothing) if fewer are available.
    """
    _check_call(movement_type, quantity, StockMovement.OUTBOUND_TYPES, "out")
    balance = _locked_balance(product, create=False)
    available = balance.quantity if balance else 0
    if available < quantity:
        raise InsufficientStock(product, quantity, available)
    balance.quantity -= quantity
    balance.save(update_fields=["quantity", "updated_at"])
    return _record(product, quantity, movement_type, created_by, notes,
                   {"sales_order_item": sales_order_item})


# --- Administrator stock adjustments -----------------------------------------

ADJUST_PERMISSION = "inventory.adjust_stockbalance"
MAX_STOCK_QUANTITY = 2_147_483_647  # PositiveIntegerField upper bound (PostgreSQL integer)


class Adjustment(models.TextChoices):
    INCREASE = "increase", "Increase stock"
    DECREASE = "decrease", "Decrease stock"


_ADJUSTMENT_MOVEMENT = {
    Adjustment.INCREASE: StockMovement.Type.ADJUSTMENT_IN,
    Adjustment.DECREASE: StockMovement.Type.ADJUSTMENT_OUT,
}


@dataclass(frozen=True)
class AdjustmentResult:
    movement: StockMovement
    quantity_before: int
    quantity_after: int


def adjust_stock(*, product, direction, quantity, reason, user, expected_quantity=None):
    """
    Increase or decrease `product`'s stock by `quantity` (a positive integer)
    for `reason` (required), as `user`, who needs adjust_stockbalance.

    Runs in its own transaction: the product row and its balance are locked
    and the current quantity re-read under the lock, then the balance is
    updated and an ADJUSTMENT_IN / ADJUSTMENT_OUT movement recorded with the
    reason in `notes`, all or nothing. A decrease below zero raises
    InsufficientStock.

    expected_quantity: the stock level the user reviewed before submitting.
    If given and the stock has changed since, nothing is changed and a
    ValidationError (code "stock_changed") asks them to review again.

    Returns an AdjustmentResult with the movement and the before/after stock.
    """
    if not user.has_perm(ADJUST_PERMISSION):
        raise PermissionDenied("You can't adjust stock.")
    if direction not in _ADJUSTMENT_MOVEMENT:
        raise ValidationError("Choose whether to increase or decrease stock.", code="invalid_direction")
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
        raise ValidationError("The adjustment quantity must be a whole number greater than zero.",
                              code="invalid_quantity")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("A reason is required for every stock adjustment.", code="reason_required")

    with transaction.atomic():
        locked = lock_products([product.pk])
        if product.pk not in locked:
            raise ValidationError("This product no longer exists.", code="product_missing")
        product = locked[product.pk]
        before = locked_stock_levels([product.pk])[product.pk]

        if expected_quantity is not None and expected_quantity != before:
            raise ValidationError(
                "Stock for %(product)s changed from %(expected)d to %(current)d while you were "
                "reviewing it. Check the current quantity and submit again.",
                code="stock_changed",
                params={"product": product, "expected": expected_quantity, "current": before})

        movement_type = _ADJUSTMENT_MOVEMENT[direction]
        if direction == Adjustment.INCREASE:
            if before + quantity > MAX_STOCK_QUANTITY:
                raise ValidationError("That increase is too large.", code="quantity_too_large")
            movement = stock_in(product=product, quantity=quantity, movement_type=movement_type,
                                created_by=user, notes=reason)
            after = before + quantity
        else:
            movement = stock_out(product=product, quantity=quantity, movement_type=movement_type,
                                 created_by=user, notes=reason)  # InsufficientStock if short
            after = before - quantity
    return AdjustmentResult(movement=movement, quantity_before=before, quantity_after=after)
