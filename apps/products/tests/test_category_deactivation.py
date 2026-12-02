"""A category can't be deactivated while it still has active products."""

import threading

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.products.models import Category, Product

from .factories import make_category, make_product

CATEGORIES_ADMIN = "/admin/products/category/"


class CategoryDeactivationModelTests(TestCase):
    def setUp(self):
        self.category = make_category("Drinks")

    def test_deactivate_without_products(self):
        self.assertTrue(self.category.deactivate())
        self.category.refresh_from_db()
        self.assertFalse(self.category.is_active)

    def test_deactivate_with_only_inactive_products(self):
        make_product("OLD-1", category=self.category, is_active=False)
        self.assertTrue(self.category.deactivate())
        self.category.refresh_from_db()
        self.assertFalse(self.category.is_active)

    def test_deactivate_with_active_products_is_refused(self):
        product = make_product("COLA-1", category=self.category)
        with self.assertRaises(ValidationError) as ctx:
            self.category.deactivate()
        self.assertEqual(ctx.exception.code, "category_has_active_products")
        self.assertIn("1 active product", ctx.exception.messages[0])
        self.category.refresh_from_db()
        product.refresh_from_db()
        self.assertTrue(self.category.is_active)
        self.assertTrue(product.is_active)  # never auto-deactivated

    def test_deactivate_already_inactive_is_a_noop(self):
        self.category.is_active = False
        self.category.save()
        self.assertFalse(self.category.deactivate())

    def test_deactivate_locks_the_category_row(self):
        with CaptureQueriesContext(connection) as queries:
            self.category.deactivate()
        self.assertTrue(any("FOR UPDATE" in q["sql"] for q in queries.captured_queries))

    def test_full_clean_rejects_deactivation_with_active_products(self):
        make_product("COLA-1", category=self.category)
        self.category.is_active = False
        with self.assertRaises(ValidationError) as ctx:
            self.category.full_clean()
        self.assertIn("is_active", ctx.exception.message_dict)

    def test_full_clean_allows_editing_an_already_inactive_category(self):
        # Legacy data: an inactive category that still has an active product.
        make_product("COLA-1", category=self.category)
        Category.objects.filter(pk=self.category.pk).update(is_active=False)
        self.category.refresh_from_db()
        self.category.description = "Edited"
        self.category.full_clean()  # no error: not a deactivation


class CategoryDeactivationViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.busy = make_category("Drinks")
        cls.empty = make_category("Empty")
        cls.cola = make_product("COLA-1", category=cls.busy)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_deactivate_endpoint_refuses_category_with_active_products(self):
        response = self.client.post(
            reverse("products:category_deactivate", args=[self.busy.pk]), follow=True
        )
        self.assertRedirects(response, reverse("products:category_list"))
        self.assertContains(response, "still has 1 active product(s)")
        self.assertContains(response, "alert-danger")
        self.busy.refresh_from_db()
        self.cola.refresh_from_db()
        self.assertTrue(self.busy.is_active)
        self.assertTrue(self.cola.is_active)

    def test_deactivate_endpoint_allows_category_without_active_products(self):
        response = self.client.post(
            reverse("products:category_deactivate", args=[self.empty.pk]), follow=True
        )
        self.assertContains(response, "Category “Empty” deactivated.")
        self.empty.refresh_from_db()
        self.assertFalse(self.empty.is_active)

    def test_edit_form_refuses_unchecking_active_with_active_products(self):
        response = self.client.post(
            reverse("products:category_edit", args=[self.busy.pk]), {"name": "Drinks"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("is_active", response.context["form"].errors)
        self.assertContains(response, "still has 1 active product(s)")
        self.busy.refresh_from_db()
        self.assertTrue(self.busy.is_active)

    def test_edit_form_allows_deactivating_category_without_active_products(self):
        response = self.client.post(
            reverse("products:category_edit", args=[self.empty.pk]), {"name": "Empty"}
        )
        self.assertRedirects(response, reverse("products:category_list"))
        self.empty.refresh_from_db()
        self.assertFalse(self.empty.is_active)

    def test_list_disables_deactivate_button_for_category_with_active_products(self):
        response = self.client.get(reverse("products:category_list"))
        self.assertNotContains(
            response, reverse("products:category_deactivate", args=[self.busy.pk])
        )
        self.assertContains(
            response, reverse("products:category_deactivate", args=[self.empty.pk])
        )

    def test_admin_change_form_refuses_deactivation(self):
        response = self.client.post(
            f"{CATEGORIES_ADMIN}{self.busy.pk}/change/", {"name": "Drinks", "description": ""}
        )
        self.assertEqual(response.status_code, 200)  # form redisplayed with error
        self.busy.refresh_from_db()
        self.assertTrue(self.busy.is_active)

    def test_admin_action_skips_categories_with_active_products(self):
        response = self.client.post(
            CATEGORIES_ADMIN,
            {"action": "deactivate_categories", "_selected_action": [self.busy.pk, self.empty.pk]},
            follow=True,
        )
        self.assertContains(response, "still has 1 active product(s)")
        self.busy.refresh_from_db()
        self.empty.refresh_from_db()
        self.assertTrue(self.busy.is_active)
        self.assertFalse(self.empty.is_active)


class CategoryDeactivationConcurrencyTests(TransactionTestCase):
    """
    A product being saved into a category holds that category's row lock
    until it commits, so a concurrent deactivation waits and then sees it.
    """

    serialized_rollback = True  # keep the role groups for later test cases

    def test_deactivation_waits_for_in_flight_product_and_then_refuses(self):
        category = make_category("Drinks")
        outcome = {}

        def deactivate_in_other_connection():
            try:
                Category.objects.get(pk=category.pk).deactivate()
                outcome["result"] = "deactivated"
            except ValidationError:
                outcome["result"] = "refused"
            finally:
                connection.close()

        with transaction.atomic():
            product = Product(
                name="Cola", sku="COLA-1", category=category, cost_price=1, selling_price=2
            )
            product.full_clean()  # takes the category row lock
            product.save()
            worker = threading.Thread(target=deactivate_in_other_connection)
            worker.start()
            worker.join(timeout=0.5)
            self.assertTrue(worker.is_alive(), "deactivation should block on the row lock")
        worker.join(timeout=10)

        self.assertEqual(outcome.get("result"), "refused")
        category.refresh_from_db()
        self.assertTrue(category.is_active)
