"""
Suppliers and customers: the companies and people the business buys from
and sells to.

Records are deactivated (is_active=False), never deleted: no role holds a
delete_* permission. Future purchasing and sales models should reference
these with on_delete=models.PROTECT so historical orders always keep their
supplier/customer. New purchases and sales must offer only
``Supplier.objects.active()`` / ``Customer.objects.active()``.
"""

from django.db import models
from django.db.models import Q

ACTIVE_HELP = "Inactive records stay available for history but can't be used for new transactions."


class ActiveQuerySet(models.QuerySet):
    def active(self):
        """Records that may be chosen for new transactions."""
        return self.filter(is_active=True)


def _strip_text(instance, field_names):
    for name in field_names:
        value = getattr(instance, name)
        if isinstance(value, str):
            setattr(instance, name, value.strip())


class Supplier(models.Model):
    name = models.CharField(max_length=200)
    contact_person = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField("active", default=True, help_text=ACTIVE_HELP)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ActiveQuerySet.as_manager()

    TEXT_FIELDS = ("name", "contact_person", "email", "phone", "address", "notes")

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.CheckConstraint(condition=~Q(name=""), name="parties_supplier_name_not_empty"),
        ]

    def __str__(self):
        return self.name

    def clean_fields(self, exclude=None):
        # Strip first, so "  " fails the required check and " a@b.com " is valid.
        _strip_text(self, self.TEXT_FIELDS)
        super().clean_fields(exclude=exclude)

    def save(self, *args, **kwargs):
        _strip_text(self, self.TEXT_FIELDS)
        super().save(*args, **kwargs)


class Customer(models.Model):
    name = models.CharField(max_length=200)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField("active", default=True, help_text=ACTIVE_HELP)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ActiveQuerySet.as_manager()

    TEXT_FIELDS = ("name", "email", "phone", "address", "notes")

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.CheckConstraint(condition=~Q(name=""), name="parties_customer_name_not_empty"),
        ]

    def __str__(self):
        return self.name

    def clean_fields(self, exclude=None):
        # Strip first, so "  " fails the required check and " a@b.com " is valid.
        _strip_text(self, self.TEXT_FIELDS)
        super().clean_fields(exclude=exclude)

    def save(self, *args, **kwargs):
        _strip_text(self, self.TEXT_FIELDS)
        super().save(*args, **kwargs)
