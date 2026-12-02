"""
Purchase orders and their lines.

Lifecycle:  Draft -> Submitted -> Partially received -> Received

Only drafts can be edited. Submitting and receiving go through
apps.purchasing.services, which lock rows and validate under the lock; the
model-level checks below back them up for forms and the admin.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from apps.parties.models import Supplier
from apps.products.models import MONEY, Product

ZERO = Decimal("0.00")


class PurchaseOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted"
        PARTIALLY_RECEIVED = "partially_received", "Partially received"
        RECEIVED = "received", "Received"

    # Allowed status changes. Nothing ever returns to Draft, and Received is final.
    TRANSITIONS = {
        Status.DRAFT: {Status.SUBMITTED},
        Status.SUBMITTED: {Status.PARTIALLY_RECEIVED, Status.RECEIVED},
        Status.PARTIALLY_RECEIVED: {Status.PARTIALLY_RECEIVED, Status.RECEIVED},
        Status.RECEIVED: set(),
    }
    RECEIVABLE = frozenset({Status.SUBMITTED, Status.PARTIALLY_RECEIVED})

    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchase_orders")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="purchase_orders"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    order_date = models.DateField(default=timezone.localdate)
    expected_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-order_date", "-pk"]
        permissions = [("receive_purchaseorder", "Can receive goods against purchase orders")]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["draft", "submitted", "partially_received", "received"]),
                name="purchasing_purchaseorder_status_valid",
            ),
            models.CheckConstraint(
                condition=Q(expected_date__isnull=True) | Q(expected_date__gte=F("order_date")),
                name="purchasing_purchaseorder_expected_after_order",
                violation_error_message="The expected date can't be before the order date.",
            ),
        ]

    def __str__(self):
        return self.number

    @property
    def number(self):
        return f"PO-{self.pk:05d}" if self.pk else "New purchase order"

    @property
    def is_draft(self):
        return self.status == self.Status.DRAFT

    @property
    def is_receivable(self):
        return self.status in self.RECEIVABLE

    @property
    def total(self):
        """Sum of line totals (Decimal). Uses prefetched items when available."""
        return sum((item.line_total for item in self.items.all()), ZERO)

    def can_transition_to(self, status):
        return status in self.TRANSITIONS[self.Status(self.status)]

    def transition_to(self, status):
        if not self.can_transition_to(status):
            raise ValidationError(
                "A %(current)s purchase order can't become %(new)s.",
                code="invalid_transition",
                params={"current": self.get_status_display().lower(),
                        "new": self.Status(status).label.lower()},
            )
        self.status = status

    def receiving_status(self):
        """The status implied by the (current) received quantities."""
        items = list(self.items.all())
        if items and all(i.quantity_received >= i.quantity_ordered for i in items):
            return self.Status.RECEIVED
        if any(i.quantity_received for i in items):
            return self.Status.PARTIALLY_RECEIVED
        return self.Status.SUBMITTED

    def clean(self):
        super().clean()
        if not self._state.adding:
            stored = PurchaseOrder.objects.filter(pk=self.pk).values("status", "supplier_id").first()
            if stored and stored["status"] != self.Status.DRAFT:
                raise ValidationError("Only draft purchase orders can be edited.", code="locked")
            supplier_changed = stored is None or stored["supplier_id"] != self.supplier_id
        else:
            supplier_changed = True
        if supplier_changed and self.supplier_id and not self.supplier.is_active:
            raise ValidationError({"supplier": "This supplier is inactive and can't be selected."})
        if self.expected_date and self.order_date and self.expected_date < self.order_date:
            raise ValidationError({"expected_date": "The expected date can't be before the order date."})


class PurchaseOrderItem(models.Model):
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="purchase_order_items")
    quantity_ordered = models.PositiveIntegerField()
    quantity_received = models.PositiveIntegerField(default=0)
    # Historical snapshot: copied from Product.cost_price when the line is
    # added (or overridden with the negotiated price). Never recalculated.
    unit_cost = models.DecimalField(**MONEY)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["purchase_order", "product"],
                name="purchasing_item_product_once_per_order",
                violation_error_message="This product is already on the purchase order.",
            ),
            models.CheckConstraint(
                condition=Q(quantity_ordered__gt=0), name="purchasing_item_quantity_ordered_positive"
            ),
            models.CheckConstraint(
                condition=Q(quantity_received__gte=0),
                name="purchasing_item_quantity_received_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(quantity_received__lte=F("quantity_ordered")),
                name="purchasing_item_received_within_ordered",
                violation_error_message="Received quantity can't exceed the ordered quantity.",
            ),
            models.CheckConstraint(
                condition=Q(unit_cost__gte=0), name="purchasing_item_unit_cost_non_negative"
            ),
        ]

    def __str__(self):
        return f"{self.product} × {self.quantity_ordered}"

    @property
    def quantity_remaining(self):
        return max(self.quantity_ordered - self.quantity_received, 0)

    @property
    def is_fully_received(self):
        return self.quantity_received >= self.quantity_ordered

    @property
    def line_total(self):
        if self.unit_cost is None or self.quantity_ordered is None:
            return ZERO
        return self.unit_cost * self.quantity_ordered  # Decimal × int stays Decimal

    def clean(self):
        super().clean()
        if self.purchase_order_id and not self.purchase_order.is_draft:
            raise ValidationError("Lines can only be changed on draft purchase orders.", code="locked")
        if self.product_id and not self.product.is_active:
            original = None
            if not self._state.adding:
                original = PurchaseOrderItem.objects.filter(pk=self.pk).values_list(
                    "product_id", flat=True).first()
            if original != self.product_id:
                raise ValidationError({"product": "This product is inactive and can't be ordered."})
        if self.unit_cost is not None and self.unit_cost < 0:
            raise ValidationError({"unit_cost": "Unit cost can't be negative."})
        if (self.quantity_ordered is not None and self.quantity_received is not None
                and self.quantity_received > self.quantity_ordered):
            raise ValidationError({"quantity_received": "Received quantity can't exceed the ordered quantity."})
