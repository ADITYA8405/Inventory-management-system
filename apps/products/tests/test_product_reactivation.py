"""An active product must always belong to an active category."""

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.products.models import Category, Product

from .factories import make_category, make_product

PRODUCTS_ADMIN = "/admin/products/product/"
MESSAGE = "Reactivate the category first"


def deactivate_category(category):
    """Simulate legacy/direct state without going through the guarded paths."""
    Category.objects.filter(pk=category.pk).update(is_active=False)
    category.refresh_from_db()


class ReactivationTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.retired = make_category("Retired")
        cls.drinks = make_category("Drinks")
        cls.dormant = make_product("DORM-1", category=cls.retired, is_active=False, name="Dormant")
        cls.legacy = make_product("LEG-1", category=cls.retired, name="Legacy")  # active
        cls.sibling = make_product("SIB-1", category=cls.retired, is_active=False, name="Sibling")
        deactivate_category(cls.retired)

    def setUp(self):
        self.client.force_login(self.admin)

    def form_data(self, product, **overrides):
        data = {
            "name": product.name,
            "sku": product.sku,
            "category": product.category_id,
            "description": "",
            "cost_price": "1.00",
            "selling_price": "2.00",
            "low_stock_threshold": "5",
            "is_active": "on",
        }
        data.update(overrides)
        return {k: v for k, v in data.items() if v is not None}

    def assert_unchanged(self):
        """Nothing was auto-reactivated or modified elsewhere."""
        for obj, active in ((self.retired, False), (self.dormant, False),
                            (self.sibling, False), (self.legacy, True)):
            obj.refresh_from_db()
            self.assertEqual(obj.is_active, active, obj)


class ProductModelRuleTests(ReactivationTestCase):
    def test_full_clean_refuses_reactivation_in_inactive_category(self):
        self.dormant.is_active = True
        with self.assertRaises(ValidationError) as ctx:
            self.dormant.full_clean()
        self.assertIn(MESSAGE, ctx.exception.message_dict["is_active"][0])

    def test_inactive_product_in_inactive_category_stays_editable(self):
        self.dormant.name = "Renamed"
        self.dormant.full_clean()

    def test_legacy_active_product_stays_editable(self):
        self.legacy.name = "Renamed"
        self.legacy.full_clean()  # not reactivation: already active

    def test_reactivation_allowed_when_moved_to_active_category(self):
        self.dormant.category = self.drinks
        self.dormant.is_active = True
        self.dormant.full_clean()

    def test_activate_refuses_and_changes_nothing(self):
        with self.assertRaises(ValidationError) as ctx:
            self.dormant.activate()
        self.assertEqual(ctx.exception.code, "category_inactive")
        self.assertIn("“Retired”", ctx.exception.messages[0])
        self.assert_unchanged()

    def test_activate_in_active_category(self):
        product = make_product("OK-1", category=self.drinks, is_active=False)
        self.assertTrue(product.activate())
        product.refresh_from_db()
        self.assertTrue(product.is_active)
        self.assertFalse(product.activate())  # already active: no-op

    def test_activate_locks_category_row(self):
        product = make_product("OK-1", category=self.drinks, is_active=False)
        with CaptureQueriesContext(connection) as queries:
            product.activate()
        locks = [q["sql"] for q in queries.captured_queries if "FOR UPDATE" in q["sql"]]
        self.assertTrue(any("products_category" in sql for sql in locks))


class ProductEditViewTests(ReactivationTestCase):
    def test_edit_refuses_reactivation_with_clear_error(self):
        response = self.client.post(
            reverse("products:product_edit", args=[self.dormant.pk]), self.form_data(self.dormant)
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("is_active", response.context["form"].errors)
        self.assertContains(response, MESSAGE)
        self.assertContains(response, "is-invalid")
        self.assert_unchanged()

    def test_edit_inactive_product_without_reactivating(self):
        response = self.client.post(
            reverse("products:product_edit", args=[self.dormant.pk]),
            self.form_data(self.dormant, name="Dormant v2", is_active=None),
        )
        self.assertRedirects(response, reverse("products:product_detail", args=[self.dormant.pk]))
        self.dormant.refresh_from_db()
        self.assertEqual(self.dormant.name, "Dormant v2")
        self.assertFalse(self.dormant.is_active)

    def test_edit_reactivates_after_moving_to_active_category(self):
        response = self.client.post(
            reverse("products:product_edit", args=[self.dormant.pk]),
            self.form_data(self.dormant, category=self.drinks.pk),
        )
        self.assertRedirects(response, reverse("products:product_detail", args=[self.dormant.pk]))
        self.dormant.refresh_from_db()
        self.assertTrue(self.dormant.is_active)
        self.assertEqual(self.dormant.category, self.drinks)

    def test_edit_reactivates_after_category_reactivated(self):
        Category.objects.filter(pk=self.retired.pk).update(is_active=True)
        response = self.client.post(
            reverse("products:product_edit", args=[self.dormant.pk]), self.form_data(self.dormant)
        )
        self.assertEqual(response.status_code, 302)
        self.dormant.refresh_from_db()
        self.assertTrue(self.dormant.is_active)

    def test_legacy_active_product_in_inactive_category_stays_editable(self):
        response = self.client.post(
            reverse("products:product_edit", args=[self.legacy.pk]),
            self.form_data(self.legacy, name="Legacy v2"),
        )
        self.assertRedirects(response, reverse("products:product_detail", args=[self.legacy.pk]))
        self.legacy.refresh_from_db()
        self.assertEqual(self.legacy.name, "Legacy v2")
        self.assertTrue(self.legacy.is_active)  # not silently deactivated

    def test_create_active_product_in_inactive_category_refused(self):
        response = self.client.post(
            reverse("products:product_create"),
            self.form_data(self.dormant, sku="NEW-1", category=self.retired.pk),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("category", response.context["form"].errors)
        self.assertFalse(Product.objects.filter(sku="NEW-1").exists())


class ProductAdminReactivationTests(ReactivationTestCase):
    def admin_data(self, product, **overrides):
        data = self.form_data(product, **overrides)
        data.pop("description")
        return data

    def test_admin_change_form_refuses_reactivation(self):
        response = self.client.post(
            f"{PRODUCTS_ADMIN}{self.dormant.pk}/change/", self.admin_data(self.dormant)
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, MESSAGE)
        self.assert_unchanged()

    def test_admin_change_form_keeps_legacy_product_editable(self):
        response = self.client.post(
            f"{PRODUCTS_ADMIN}{self.legacy.pk}/change/", self.admin_data(self.legacy, name="L2")
        )
        self.assertEqual(response.status_code, 302)
        self.legacy.refresh_from_db()
        self.assertEqual(self.legacy.name, "L2")
        self.assertTrue(self.legacy.is_active)

    def test_admin_add_form_refuses_inactive_category(self):
        response = self.client.post(
            f"{PRODUCTS_ADMIN}add/", self.admin_data(self.dormant, sku="NEW-2")
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Product.objects.filter(sku="NEW-2").exists())

    def test_admin_bulk_activate_skips_products_in_inactive_category(self):
        ok = make_product("OK-1", category=self.drinks, is_active=False)
        response = self.client.post(
            PRODUCTS_ADMIN,
            {"action": "activate_products", "_selected_action": [self.dormant.pk, ok.pk]},
            follow=True,
        )
        self.assertContains(response, MESSAGE)
        self.assertContains(response, "1 activated.")
        ok.refresh_from_db()
        self.assertTrue(ok.is_active)
        self.assert_unchanged()

    def test_generic_activate_action_not_offered_for_products(self):
        self.assertNotContains(self.client.get(PRODUCTS_ADMIN), 'value="activate"')
        self.client.post(
            PRODUCTS_ADMIN, {"action": "activate", "_selected_action": [self.dormant.pk]}
        )
        self.assert_unchanged()  # unknown action for products: ignored


class CategoryRulePreservedTests(ReactivationTestCase):
    def test_category_with_active_products_still_cannot_be_deactivated(self):
        product = make_product("COLA-1", category=self.drinks)
        with self.assertRaises(ValidationError):
            self.drinks.deactivate()
        self.drinks.refresh_from_db()
        product.refresh_from_db()
        self.assertTrue(self.drinks.is_active)
        self.assertTrue(product.is_active)
