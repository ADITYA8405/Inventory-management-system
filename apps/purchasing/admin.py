"""
Purchase orders in the Django admin: read-only.

Orders are created, edited (drafts only), submitted and received through the
purchasing screens, which enforce the lifecycle and update stock atomically.
The admin can't add, change or delete orders or lines and offers no bulk
actions, so it can't bypass those rules. Only staff (Administrators) reach
the admin at all.
"""

from django.contrib import admin

from .models import PurchaseOrder, PurchaseOrderItem


class ReadOnlyAdminMixin:
    actions = None

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class PurchaseOrderItemInline(ReadOnlyAdminMixin, admin.TabularInline):
    model = PurchaseOrderItem
    fields = ("product", "quantity_ordered", "quantity_received", "unit_cost")
    readonly_fields = fields
    extra = 0


@admin.register(PurchaseOrder)
class PurchaseOrderAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("number", "supplier", "status", "order_date", "expected_date", "created_by")
    list_filter = ("status", "order_date")
    search_fields = ("supplier__name", "notes")
    list_select_related = ("supplier", "created_by")
    date_hierarchy = "order_date"
    ordering = ("-order_date", "-pk")
    readonly_fields = ("supplier", "created_by", "status", "order_date", "expected_date", "notes",
                       "created_at", "updated_at")
    inlines = [PurchaseOrderItemInline]

    @admin.display(description="Number", ordering="pk")
    def number(self, obj):
        return obj.number
