"""
Sales orders in the Django admin: read-only.

Orders are created, edited (drafts), confirmed and cancelled through the
sales screens, which enforce the lifecycle, ownership and stock rules
atomically. The admin can't add, change or delete orders or lines and has no
bulk actions, so it can't change a status or stock. Only staff
(Administrators) reach the admin.
"""

from django.contrib import admin

from apps.purchasing.admin import ReadOnlyAdminMixin

from .models import SalesOrder, SalesOrderItem


class SalesOrderItemInline(ReadOnlyAdminMixin, admin.TabularInline):
    model = SalesOrderItem
    fields = ("product", "quantity", "unit_price")
    readonly_fields = fields
    extra = 0


@admin.register(SalesOrder)
class SalesOrderAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("number", "customer_display", "status", "order_date", "created_by",
                    "confirmed_at", "cancelled_at")
    list_filter = ("status", "order_date")
    search_fields = ("customer__name", "notes", "created_by__username")
    list_select_related = ("customer", "created_by")
    date_hierarchy = "order_date"
    ordering = ("-order_date", "-pk")
    readonly_fields = ("customer", "created_by", "status", "order_date", "notes", "confirmed_at",
                       "confirmed_by", "cancelled_at", "cancelled_by", "created_at", "updated_at")
    inlines = [SalesOrderItemInline]

    @admin.display(description="Number", ordering="pk")
    def number(self, obj):
        return obj.number

    @admin.display(description="Customer", ordering="customer__name")
    def customer_display(self, obj):
        return obj.customer_name
