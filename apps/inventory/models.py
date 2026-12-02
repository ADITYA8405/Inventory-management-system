"""
Minimal stock foundation: one balance per product and an append-only ledger
of movements. There is a single inventory location, so no warehouse model.

Never write to these models directly. Change stock only through
apps.inventory.services (which locks rows and records a movement for every
change): stock_in() for purchase receipts and sale cancellations,
stock_out() for sales, adjust_stock() for Administrator stock adjustments.

Stock status (in stock / low / out) is derived from the balance and
Product.low_stock_threshold when queried (services.with_stock_status); it
is never stored.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.products.models import Product


class StockBalance(models.Model):
    product = models.OneToOneField(Product, on_delete=models.PROTECT, related_name="stock_balance")
    quantity = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["product__name"]
        permissions = [("adjust_stockbalance", "Can adjust stock levels")]
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gte=0), name="inventory_stockbalance_quantity_non_negative"
            ),
        ]

    def __str__(self):
        return f"{self.product}: {self.quantity}"


class StockMovement(models.Model):
    """
    One stock change. Quantities are always positive; the type gives the
    direction (receipts, sale cancellations and incoming adjustments add
    stock; sales and outgoing adjustments remove it). Order movements are
    linked to the order line that caused it; adjustments have no order line
    and always carry their reason in `notes`.
    """

    class Type(models.TextChoices):
        PURCHASE_RECEIPT = "purchase_receipt", "Purchase receipt"
        SALE = "sale", "Sale"
        SALE_CANCELLATION = "sale_cancellation", "Sale cancellation"
        ADJUSTMENT_IN = "adjustment_in", "Adjustment (increase)"
        ADJUSTMENT_OUT = "adjustment_out", "Adjustment (decrease)"

    INBOUND_TYPES = frozenset({Type.PURCHASE_RECEIPT, Type.SALE_CANCELLATION, Type.ADJUSTMENT_IN})
    OUTBOUND_TYPES = frozenset({Type.SALE, Type.ADJUSTMENT_OUT})
    SALES_TYPES = frozenset({Type.SALE, Type.SALE_CANCELLATION})
    ADJUSTMENT_TYPES = frozenset({Type.ADJUSTMENT_IN, Type.ADJUSTMENT_OUT})

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="stock_movements")
    movement_type = models.CharField(max_length=32, choices=Type.choices)
    quantity = models.PositiveIntegerField()
    purchase_order_item = models.ForeignKey(
        "purchasing.PurchaseOrderItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_movements",
    )
    sales_order_item = models.ForeignKey(
        "sales.SalesOrderItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_movements",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="stock_movements"
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gt=0), name="inventory_stockmovement_quantity_positive"
            ),
            models.CheckConstraint(
                condition=Q(movement_type__in=["purchase_receipt", "sale", "sale_cancellation",
                                               "adjustment_in", "adjustment_out"]),
                name="inventory_stockmovement_type_allowed",
            ),
            # A purchase receipt always records which order line it came from.
            models.CheckConstraint(
                condition=~Q(movement_type="purchase_receipt") | Q(purchase_order_item__isnull=False),
                name="inventory_stockmovement_receipt_has_item",
            ),
            # Sales movements always record their sales order line...
            models.CheckConstraint(
                condition=~Q(movement_type__in=["sale", "sale_cancellation"])
                | Q(sales_order_item__isnull=False),
                name="inventory_stockmovement_sale_has_item",
            ),
            # ...and a movement belongs to at most one kind of order line.
            models.CheckConstraint(
                condition=Q(purchase_order_item__isnull=True) | Q(sales_order_item__isnull=True),
                name="inventory_stockmovement_single_source",
            ),
            # An adjustment is never tied to an order and always records why.
            models.CheckConstraint(
                condition=~Q(movement_type__in=["adjustment_in", "adjustment_out"])
                | (Q(purchase_order_item__isnull=True) & Q(sales_order_item__isnull=True)
                   & ~Q(notes="")),
                name="inventory_stockmovement_adjustment_has_reason",
            ),
            # A sales line is deducted at most once and restored at most once.
            models.UniqueConstraint(
                fields=["sales_order_item", "movement_type"],
                condition=Q(sales_order_item__isnull=False),
                name="inventory_stockmovement_once_per_sales_item",
            ),
        ]

    @property
    def is_inbound(self):
        return self.movement_type in self.INBOUND_TYPES

    @property
    def is_adjustment(self):
        return self.movement_type in self.ADJUSTMENT_TYPES

    @property
    def source_order(self):
        """The purchase or sales order behind this movement, or None (adjustments)."""
        if self.purchase_order_item_id:
            return self.purchase_order_item.purchase_order
        if self.sales_order_item_id:
            return self.sales_order_item.sales_order
        return None

    @property
    def signed_quantity(self):
        return self.quantity if self.is_inbound else -self.quantity

    def __str__(self):
        return f"{self.get_movement_type_display()}: {self.product} {self.signed_quantity:+d}"
