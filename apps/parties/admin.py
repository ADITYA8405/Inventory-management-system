"""
Suppliers and customers in the Django admin.

Only staff reach the admin, and staff status follows the Administrator role
(see accounts.admin.sync_staff_status), so Sales Employees never get here.
Within the admin, Django's model permissions apply: Administrators can
view/add/change (no delete, so no delete action either). The bulk actions
require the change permission and only flip is_active; no related data is
touched. (update() skips auto_now, so updated_at is set explicitly.)
"""

from django.contrib import admin, messages
from django.utils import timezone

from .models import Customer, Supplier


@admin.action(description="Deactivate selected", permissions=["change"])
def deactivate(modeladmin, request, queryset):
    updated = queryset.filter(is_active=True).update(is_active=False, updated_at=timezone.now())
    modeladmin.message_user(request, f"{updated} deactivated.", messages.SUCCESS)


@admin.action(description="Activate selected", permissions=["change"])
def activate(modeladmin, request, queryset):
    updated = queryset.filter(is_active=False).update(is_active=True, updated_at=timezone.now())
    modeladmin.message_user(request, f"{updated} activated.", messages.SUCCESS)


class PartyAdmin(admin.ModelAdmin):
    list_filter = ("is_active",)
    ordering = ("name", "pk")
    readonly_fields = ("created_at", "updated_at")
    actions = [deactivate, activate]


@admin.register(Supplier)
class SupplierAdmin(PartyAdmin):
    list_display = ("name", "contact_person", "email", "phone", "is_active", "updated_at")
    search_fields = ("name", "contact_person", "email", "phone")


@admin.register(Customer)
class CustomerAdmin(PartyAdmin):
    list_display = ("name", "email", "phone", "is_active", "updated_at")
    search_fields = ("name", "email", "phone")
