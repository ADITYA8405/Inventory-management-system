"""
Stock in the Django admin: read-only.

Stock changes only through apps.inventory.services (receiving purchase
orders, confirming and cancelling sales, and Administrator adjustments on
the /inventory/ screens), which records a movement for every change.
Balances and movements can't be added, edited or deleted here, and there
are no bulk actions.
"""

from django.contrib import admin

from apps.purchasing.admin import ReadOnlyAdminMixin

from .models import StockBalance, StockMovement


@admin.register(StockBalance)
class StockBalanceAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("product", "sku", "quantity", "updated_at")
    search_fields = ("product__name", "product__sku")
    list_select_related = ("product",)
    ordering = ("product__name",)
    readonly_fields = ("product", "quantity", "created_at", "updated_at")

    @admin.display(description="SKU", ordering="product__sku")
    def sku(self, obj):
        return obj.product.sku


@admin.register(StockMovement)
class StockMovementAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("created_at", "movement_type", "product", "signed_quantity", "source",
                    "created_by")
    list_filter = ("movement_type", "created_at")
    search_fields = ("product__name", "product__sku", "notes")
    list_select_related = ("product", "created_by", "purchase_order_item__purchase_order",
                           "sales_order_item__sales_order")
    date_hierarchy = "created_at"
    ordering = ("-created_at", "-pk")
    readonly_fields = ("product", "movement_type", "quantity", "purchase_order_item",
                       "sales_order_item", "created_by", "notes", "created_at")

    @admin.display(description="Quantity", ordering="quantity")
    def signed_quantity(self, obj):
        return f"{obj.signed_quantity:+d}"

    @admin.display(description="Order")
    def source(self, obj):
        order = obj.source_order
        return order.number if order else "—"
