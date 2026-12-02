"""
Products in the Django admin.

Access follows the model permissions granted to the roles: Administrators
can view/add/change (no delete); Sales Employees are not staff and never
reach the admin. The model's clean() blocks choosing an inactive category,
reactivating a product whose category is inactive, and deactivating a category that still has active products (the admin's
change form runs in a transaction, so the row locks taken there hold).
"""

from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q

from .models import Category, Product


@admin.action(description="Deactivate selected", permissions=["change"])
def deactivate(modeladmin, request, queryset):
    updated = queryset.filter(is_active=True).update(is_active=False)
    modeladmin.message_user(request, f"{updated} deactivated.", messages.SUCCESS)


@admin.action(description="Activate selected", permissions=["change"])
def activate(modeladmin, request, queryset):
    updated = queryset.filter(is_active=False).update(is_active=True)
    modeladmin.message_user(request, f"{updated} activated.", messages.SUCCESS)


@admin.action(description="Activate selected", permissions=["change"])
def activate_products(modeladmin, request, queryset):
    """Unlike the generic action, refuses products whose category is inactive."""
    activated = 0
    for product in queryset.filter(is_active=False):
        try:
            activated += product.activate()
        except ValidationError as error:
            modeladmin.message_user(request, f"{product}: {' '.join(error.messages)}", messages.ERROR)
    modeladmin.message_user(request, f"{activated} activated.", messages.SUCCESS)


@admin.action(description="Deactivate selected", permissions=["change"])
def deactivate_categories(modeladmin, request, queryset):
    """Unlike the generic action, refuses categories with active products."""
    deactivated = 0
    for category in queryset.filter(is_active=True):
        try:
            deactivated += category.deactivate()
        except ValidationError as error:
            modeladmin.message_user(request, " ".join(error.messages), messages.ERROR)
    modeladmin.message_user(request, f"{deactivated} deactivated.", messages.SUCCESS)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "active_products", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("name",)
    readonly_fields = ("created_at", "updated_at")
    actions = [deactivate_categories, activate]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _active_products=Count("products", filter=Q(products__is_active=True))
        )

    @admin.display(description="Active products", ordering="_active_products")
    def active_products(self, obj):
        return obj._active_products


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "sku", "category", "cost_price", "selling_price", "is_active")
    list_filter = ("is_active", "category")
    search_fields = ("name", "sku")
    list_select_related = ("category",)
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("category",)
    actions = [deactivate, activate_products]
