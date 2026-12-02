from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from apps.products.models import Category, Product

from .factories import make_category, make_product


class CategoryModelTests(TestCase):
    def test_create_category_with_defaults(self):
        category = make_category("Snacks", description="Chips and nuts")
        self.assertTrue(category.is_active)
        self.assertIsNotNone(category.created_at)
        self.assertIsNotNone(category.updated_at)
        self.assertEqual(str(category), "Snacks")

    def test_name_is_unique_case_insensitively_in_validation(self):
        make_category("Snacks")
        with self.assertRaisesMessage(ValidationError, "A category with this name already exists."):
            Category(name="sNaCkS").full_clean()

    def test_name_is_unique_case_insensitively_in_database(self):
        make_category("Snacks")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Category.objects.create(name="SNACKS")

    def test_empty_name_rejected_by_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Category.objects.create(name="")

    def test_category_with_products_cannot_be_deleted(self):
        product = make_product()
        with self.assertRaises(ProtectedError):
            product.category.delete()


class ProductModelTests(TestCase):
    def setUp(self):
        self.category = make_category()

    def build(self, **overrides):
        data = {
            "name": "Cola 330ml",
            "sku": "bev-001",
            "category": self.category,
            "cost_price": Decimal("0.40"),
            "selling_price": Decimal("1.20"),
        }
        data.update(overrides)
        return Product(**data)

    def test_create_product_with_defaults(self):
        product = self.build()
        product.full_clean()
        product.save()
        product.refresh_from_db()
        self.assertEqual(product.sku, "BEV-001")  # normalised to upper case
        self.assertEqual(product.low_stock_threshold, 10)
        self.assertTrue(product.is_active)
        self.assertIsInstance(product.selling_price, Decimal)
        self.assertEqual(product.selling_price, Decimal("1.20"))

    def test_product_has_no_stock_field(self):
        field_names = {f.name for f in Product._meta.get_fields()}
        self.assertFalse({"stock", "quantity", "stock_quantity"} & field_names)

    def test_sku_unique(self):
        self.build().save()
        with self.assertRaisesMessage(ValidationError, "A product with this SKU already exists."):
            self.build(name="Other").full_clean()

    def test_sku_unique_case_insensitively_in_validation(self):
        self.build(sku="BEV-001").save()
        with self.assertRaisesMessage(ValidationError, "A product with this SKU already exists."):
            self.build(sku="Bev-001").full_clean()

    def test_sku_unique_case_insensitively_in_database(self):
        self.build(sku="BEV-001").save()
        # bulk_create skips save() normalisation; the DB constraint still holds.
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.bulk_create([self.build(sku="bev-001")])

    def test_sku_format_validated(self):
        with self.assertRaises(ValidationError) as ctx:
            self.build(sku="has space").full_clean()
        self.assertIn("sku", ctx.exception.message_dict)

    def test_negative_prices_rejected_by_validation(self):
        for field in ("cost_price", "selling_price"):
            with self.subTest(field=field), self.assertRaises(ValidationError) as ctx:
                self.build(**{field: Decimal("-0.01")}).full_clean()
            self.assertIn(field, ctx.exception.message_dict)
            self.assertNotIn("__all__", ctx.exception.message_dict)  # no duplicate error

    def test_negative_prices_rejected_by_database(self):
        for field in ("cost_price", "selling_price"):
            with self.subTest(field=field):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self.build(**{field: Decimal("-1")}).save()

    def test_zero_price_allowed(self):
        self.build(cost_price=Decimal("0"), selling_price=Decimal("0")).full_clean()

    def test_category_is_required(self):
        with self.assertRaises(ValidationError) as ctx:
            self.build(category=None).full_clean()
        self.assertIn("category", ctx.exception.message_dict)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.create(name="X", sku="X1", cost_price=1, selling_price=1)

    def test_new_product_cannot_use_inactive_category(self):
        inactive = make_category("Retired", is_active=False)
        with self.assertRaises(ValidationError) as ctx:
            self.build(category=inactive).full_clean()
        self.assertIn("category", ctx.exception.message_dict)

    def test_existing_product_cannot_move_to_inactive_category(self):
        product = self.build()
        product.save()
        product.category = make_category("Retired", is_active=False)
        with self.assertRaises(ValidationError):
            product.full_clean()

    def test_product_in_later_deactivated_category_stays_valid(self):
        product = self.build()
        product.save()
        self.category.is_active = False
        self.category.save()
        product.refresh_from_db()
        product.name = "Renamed"
        product.full_clean()  # no error: category unchanged

    def test_active_queryset_excludes_inactive_products(self):
        active = make_product("A-1", category=self.category)
        make_product("I-1", category=self.category, is_active=False)
        self.assertEqual(list(Product.objects.active()), [active])
