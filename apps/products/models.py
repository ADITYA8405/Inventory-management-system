"""
Product catalogue: what is sold and at what price.

Stock quantities deliberately do NOT live here. Stock will be tracked by a
separate inventory module (balances and movements) that references Product.
"""

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models, transaction
from django.db.models import Q
from django.db.models.functions import Lower, Upper

# Money: up to 9,999,999,999.99 with exact decimal arithmetic.
MONEY = {"max_digits": 12, "decimal_places": 2}

sku_validator = RegexValidator(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    "Use letters, digits, hyphens, dots or underscores, starting with a letter or digit.",
)


def _locked(queryset):
    """
    SELECT ... FOR UPDATE when inside a transaction, so a check and the save
    that follows it can't interleave with a concurrent writer. Outside a
    transaction (e.g. a bare full_clean() in a shell) it's a plain read.
    """
    if transaction.get_connection(queryset.db).in_atomic_block:
        return queryset.select_for_update()
    return queryset


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Category(TimestampedModel):
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(
        "active",
        default=True,
        help_text="Inactive categories can't be chosen for new products. Deactivate instead of deleting.",
    )

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "categories"
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="products_category_name_ci_unique",
                violation_error_message="A category with this name already exists.",
            ),
            models.CheckConstraint(
                condition=~Q(name=""), name="products_category_name_not_empty"
            ),
        ]

    def __str__(self):
        return self.name

    def active_product_count(self):
        return self.products.filter(is_active=True).count()

    def _active_products_error(self, count):
        return ValidationError(
            "“%(name)s” still has %(count)d active product(s). Deactivate those products "
            "or move them to another category before deactivating the category.",
            code="category_has_active_products",
            params={"name": self.name, "count": count},
        )

    def clean(self):
        super().clean()
        self._validate_deactivation()

    def _validate_deactivation(self):
        """
        Block switching an active category to inactive while it still has
        active products (e.g. via the edit form or the admin). Locks the
        category row inside a transaction; product saves lock the same row,
        so no active product can be added between this check and the save.
        """
        if self.is_active or self._state.adding:
            return
        was_active = _locked(Category.objects.filter(pk=self.pk)).values_list("is_active", flat=True).first()
        if not was_active:
            return  # already inactive: editing other fields is fine
        count = self.active_product_count()
        if count:
            raise ValidationError({"is_active": self._active_products_error(count)})

    def deactivate(self):
        """
        Deactivate this category. Raises ValidationError, leaving it active,
        while it still has active products. Associated products are never
        changed. Returns True if the category was active before the call.
        """
        with transaction.atomic(using=self._state.db):
            locked = Category.objects.select_for_update().get(pk=self.pk)
            if not locked.is_active:
                self.is_active = False
                return False
            count = locked.active_product_count()
            if count:
                raise locked._active_products_error(count)
            locked.is_active = False
            locked.save(update_fields=["is_active", "updated_at"])
        self.is_active = False
        self.updated_at = locked.updated_at
        return True


class ProductQuerySet(models.QuerySet):
    def active(self):
        """Products that may be offered/sold. Sales workflows must use this."""
        return self.filter(is_active=True)


class Product(TimestampedModel):
    name = models.CharField(max_length=200)
    sku = models.CharField(
        "SKU",
        max_length=64,
        validators=[sku_validator],
        help_text="Stock keeping unit. Stored in upper case; unique regardless of case.",
    )
    # PROTECT: a category with products can never be deleted, only deactivated.
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="products")
    description = models.TextField(blank=True)
    cost_price = models.DecimalField(**MONEY, validators=[MinValueValidator(0)])
    selling_price = models.DecimalField(**MONEY, validators=[MinValueValidator(0)])
    low_stock_threshold = models.PositiveIntegerField(default=10)
    is_active = models.BooleanField(
        "active",
        default=True,
        help_text="Inactive products can't be sold but stay available for historical records.",
    )

    objects = ProductQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Upper("sku"),
                name="products_product_sku_ci_unique",
                violation_error_message="A product with this SKU already exists.",
            ),
            models.CheckConstraint(
                condition=~Q(sku=""), name="products_product_sku_not_empty"
            ),
            models.CheckConstraint(
                condition=~Q(name=""), name="products_product_name_not_empty"
            ),
            models.CheckConstraint(
                condition=Q(cost_price__gte=0), name="products_product_cost_price_non_negative"
            ),
            models.CheckConstraint(
                condition=Q(selling_price__gte=0),
                name="products_product_selling_price_non_negative",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.sku})"

    def _normalize_sku(self):
        if self.sku:
            self.sku = self.sku.strip().upper()

    def clean(self):
        super().clean()
        self._normalize_sku()
        self._validate_category_is_active()

    def _validate_category_is_active(self):
        """
        An active product must belong to an active category, so with an
        inactive category a product can't be created, moved into it, or
        reactivated. Legacy exception: a product that is *already* active in a
        since-deactivated category stays editable (it is never silently
        deactivated); likewise inactive products stay editable.
        """
        if not self.category_id:
            return
        # Lock the category row (inside a transaction) so it can't be
        # deactivated between this check and the product being saved.
        category = _locked(Category.objects.filter(pk=self.category_id)).first()
        if category is None or category.is_active:
            return
        original = None
        if not self._state.adding:
            original = Product.objects.filter(pk=self.pk).values("category_id", "is_active").first()
        if original is None or original["category_id"] != self.category_id:
            raise ValidationError({"category": "This category is inactive and can't be selected."})
        if self.is_active and not original["is_active"]:
            raise ValidationError({"is_active": self._inactive_category_error(category)})

    @staticmethod
    def _inactive_category_error(category):
        return ValidationError(
            "This product can't be reactivated because its category “%(category)s” is "
            "inactive. Reactivate the category first, or move the product to an active category.",
            code="category_inactive",
            params={"category": category.name},
        )

    def activate(self):
        """
        Reactivate this product. Raises ValidationError, leaving it inactive,
        while its category is inactive; the category is never changed.
        Locks the category row first, the same order Category.deactivate()
        uses. Returns True if the product was inactive before the call.
        """
        with transaction.atomic(using=self._state.db):
            category = Category.objects.select_for_update().get(
                pk=Product.objects.values("category_id").get(pk=self.pk)["category_id"]
            )
            locked = Product.objects.select_for_update().get(pk=self.pk)
            if locked.category_id != category.pk:  # moved meanwhile
                category = Category.objects.select_for_update().get(pk=locked.category_id)
            if locked.is_active:
                self.is_active = True
                return False
            if not category.is_active:
                raise self._inactive_category_error(category)
            locked.is_active = True
            locked.save(update_fields=["is_active", "updated_at"])
        self.is_active = True
        self.updated_at = locked.updated_at
        return True

    def save(self, *args, **kwargs):
        self._normalize_sku()
        super().save(*args, **kwargs)
