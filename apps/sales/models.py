"""
Sales orders and their lines.

Lifecycle:  Draft -> Confirmed -> Cancelled   (a draft may also be cancelled)

Drafts don't touch stock. Confirming deducts stock once per line (a SALE
movement); cancelling a confirmed sale restores it once per line (a
SALE_CANCELLATION movement). Status changes only through
apps.sales.services, which locks rows and checks permissions; the
model-level checks below back them up for forms.

Ownership: a user sees and works on only the orders they created, unless
they hold sales.view_all_salesorders (Administrators).
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.parties.models import Customer
from apps.products.models import MONEY, Product

ZERO = Decimal("0.00")

VIEW_ALL_PERMISSION = "sales.view_all_salesorders"


class SalesOrderQuerySet(models.QuerySet):
    def visible_to(self, user):
        """Orders this user may see: all of them, or only their own."""
        if user.has_perm(VIEW_ALL_PERMISSION):
            return self
        return self.filter(created_by=user) if user.is_authenticated else self.none()


class SalesOrder(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        CONFIRMED = "confirmed", "Confirmed"
        CANCELLED = "cancelled", "Cancelled"

    TRANSITIONS = {
        Status.DRAFT: {Status.CONFIRMED, Status.CANCELLED},
        Status.CONFIRMED: {Status.CANCELLED},
        Status.CANCELLED: set(),
    }

    # Null means a walk-in customer (no customer record).
    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, null=True, blank=True, related_name="sales_orders",
        help_text="Leave empty for a walk-in customer.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="sales_orders"
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    order_date = models.DateField(default=timezone.localdate)
    notes = models.TextField(blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True, editable=False)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        editable=False, related_name="+",
    )
    cancelled_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        editable=False, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = SalesOrderQuerySet.as_manager()

    class Meta:
        ordering = ["-order_date", "-pk"]
        permissions = [
            ("confirm_salesorder", "Can confirm sales orders (deducts stock)"),
            ("cancel_salesorder", "Can cancel confirmed sales orders (restores stock)"),
            ("view_all_salesorders", "Can view and manage every employee's sales orders"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["draft", "confirmed", "cancelled"]),
                name="sales_salesorder_status_valid",
            ),
            # The audit fields must match the status.
            models.CheckConstraint(
                condition=(
                    Q(status="draft", confirmed_at__isnull=True, cancelled_at__isnull=True)
                    | Q(status="confirmed", confirmed_at__isnull=False, cancelled_at__isnull=True)
                    | Q(status="cancelled", cancelled_at__isnull=False)
                ),
                name="sales_salesorder_status_timestamps",
            ),
        ]

    def __str__(self):
        return self.number

    @property
    def number(self):
        return f"SO-{self.pk:05d}" if self.pk else "New sales order"

    @property
    def customer_name(self):
        return self.customer.name if self.customer_id else "Walk-in customer"

    @property
    def is_draft(self):
        return self.status == self.Status.DRAFT

    @property
    def is_confirmed(self):
        return self.status == self.Status.CONFIRMED

    @property
    def total(self):
        return sum((item.line_total for item in self.items.all()), ZERO)

    def can_transition_to(self, status):
        return status in self.TRANSITIONS[self.Status(self.status)]

    def transition_to(self, status):
        if not self.can_transition_to(status):
            raise ValidationError(
                "A %(current)s sales order can't become %(new)s.",
                code="invalid_transition",
                params={"current": self.get_status_display().lower(),
                        "new": self.Status(status).label.lower()},
            )
        self.status = status

    def clean(self):
        super().clean()
        stored = None
        if not self._state.adding:
            stored = SalesOrder.objects.filter(pk=self.pk).values("status", "customer_id").first()
            if stored and stored["status"] != self.Status.DRAFT:
                raise ValidationError("Only draft sales orders can be edited.", code="locked")
        customer_changed = stored is None or stored["customer_id"] != self.customer_id
        if customer_changed and self.customer_id and not self.customer.is_active:
            raise ValidationError({"customer": "This customer is inactive and can't be selected."})


class SalesOrderItem(models.Model):
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="sales_order_items")
    quantity = models.PositiveIntegerField()
    # Historical snapshot of Product.selling_price, captured whenever the
    # draft line is saved (apps.sales.forms). Never changed after confirmation.
    unit_price = models.DecimalField(**MONEY)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["sales_order", "product"],
                name="sales_item_product_once_per_order",
                violation_error_message="This product is already on the sales order.",
            ),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="sales_item_quantity_positive"),
            models.CheckConstraint(condition=Q(unit_price__gte=0),
                                   name="sales_item_unit_price_non_negative"),
        ]

    def __str__(self):
        return f"{self.product} × {self.quantity}"

    @property
    def line_total(self):
        if self.unit_price is None or self.quantity is None:
            return ZERO
        return self.unit_price * self.quantity  # Decimal × int stays Decimal

    def clean(self):
        super().clean()
        if self.sales_order_id and not self.sales_order.is_draft:
            raise ValidationError("Lines can only be changed on draft sales orders.", code="locked")
        # Applies to every draft line, not only new ones: a product deactivated
        # after it was added must be removed before the draft can be saved or
        # confirmed (confirmation re-checks under lock).
        if self.product_id and not self.product.is_active:
            raise ValidationError({"product": "This product is inactive and can't be sold. Remove it."})
        if self.quantity is not None and self.quantity <= 0:
            raise ValidationError({"quantity": "Quantity must be at least 1."})
        if self.unit_price is not None and self.unit_price < 0:
            raise ValidationError({"unit_price": "Unit price can't be negative."})
