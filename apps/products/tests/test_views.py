from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.products.models import Category, Product
from apps.products.views import PRODUCTS_PER_PAGE

from .factories import make_category, make_product


def url(name, *args):
    return reverse(f"products:{name}", args=args)


class ProductsTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.drinks = make_category("Drinks")
        cls.snacks = make_category("Snacks")
        cls.retired = make_category("Retired", is_active=False)
        cls.cola = make_product("COLA-1", category=cls.drinks, name="Cola")
        cls.chips = make_product("CHIP-1", category=cls.snacks, name="Potato chips")
        cls.old = make_product("OLD-1", category=cls.drinks, name="Old soda", is_active=False)

    def product_data(self, **overrides):
        data = {
            "name": "Lemonade",
            "sku": "lem-1",
            "category": self.drinks.pk,
            "description": "",
            "cost_price": "0.50",
            "selling_price": "1.50",
            "low_stock_threshold": "5",
            "is_active": "on",
        }
        data.update(overrides)
        return {k: v for k, v in data.items() if v is not None}


class AnonymousAccessTests(ProductsTestCase):
    def test_every_page_redirects_to_login(self):
        pk = self.cola.pk
        cat = self.drinks.pk
        for path in (
            url("product_list"), url("product_detail", pk), url("product_create"),
            url("product_edit", pk), url("category_list"), url("category_create"),
            url("category_edit", cat),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertRedirects(response, f"/accounts/login/?next={path}", fetch_redirect_response=False)

    def test_deactivate_post_redirects_to_login_without_change(self):
        response = self.client.post(url("product_deactivate", self.cola.pk))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/accounts/login/"))
        self.cola.refresh_from_db()
        self.assertTrue(self.cola.is_active)


class SalesEmployeeAccessTests(ProductsTestCase):
    def setUp(self):
        self.client.force_login(self.seller)

    def test_sees_only_active_products(self):
        response = self.client.get(url("product_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.context["page"].object_list), {self.cola, self.chips})
        self.assertNotContains(response, "Old soda")

    def test_status_filter_cannot_reveal_inactive_products(self):
        response = self.client.get(url("product_list"), {"status": "inactive"})
        self.assertNotContains(response, "Old soda")
        self.assertNotContains(response, 'name="status"')

    def test_can_view_active_product_detail(self):
        response = self.client.get(url("product_detail", self.cola.pk))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cola")

    def test_inactive_product_detail_is_404(self):
        self.assertEqual(self.client.get(url("product_detail", self.old.pk)).status_code, 404)

    def test_category_list_shows_only_active_categories(self):
        response = self.client.get(url("category_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.context["categories"]), {self.drinks, self.snacks})

    def test_category_filter_offers_only_active_categories(self):
        response = self.client.get(url("product_list"))
        self.assertNotIn(self.retired, response.context["categories"])

    def test_management_controls_are_hidden(self):
        list_page = self.client.get(url("product_list"))
        self.assertNotContains(list_page, url("product_create"))
        self.assertNotContains(list_page, url("product_edit", self.cola.pk))
        detail = self.client.get(url("product_detail", self.cola.pk))
        self.assertNotContains(detail, url("product_deactivate", self.cola.pk))

    def test_cannot_create_edit_or_deactivate_products(self):
        self.assertEqual(self.client.get(url("product_create")).status_code, 403)
        self.assertEqual(self.client.post(url("product_create"), self.product_data()).status_code, 403)
        self.assertEqual(self.client.get(url("product_edit", self.cola.pk)).status_code, 403)
        self.assertEqual(
            self.client.post(url("product_edit", self.cola.pk), self.product_data(name="Hacked")).status_code, 403
        )
        self.assertEqual(self.client.post(url("product_deactivate", self.cola.pk)).status_code, 403)
        self.cola.refresh_from_db()
        self.assertEqual(self.cola.name, "Cola")
        self.assertTrue(self.cola.is_active)
        self.assertFalse(Product.objects.filter(sku="LEM-1").exists())

    def test_cannot_manage_categories(self):
        self.assertEqual(self.client.get(url("category_create")).status_code, 403)
        self.assertEqual(self.client.post(url("category_create"), {"name": "New"}).status_code, 403)
        self.assertEqual(self.client.get(url("category_edit", self.drinks.pk)).status_code, 403)
        self.assertEqual(self.client.post(url("category_deactivate", self.drinks.pk)).status_code, 403)
        self.drinks.refresh_from_db()
        self.assertTrue(self.drinks.is_active)
        self.assertFalse(Category.objects.filter(name="New").exists())

    def test_cannot_access_products_admin(self):
        response = self.client.get("/admin/products/product/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/admin/login/"))


class NoRoleAccessTests(ProductsTestCase):
    def test_user_without_role_is_forbidden(self):
        self.client.force_login(self.no_role)
        self.assertEqual(self.client.get(url("product_list")).status_code, 403)
        self.assertEqual(self.client.get(url("category_list")).status_code, 403)


class ProductListTests(ProductsTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def listed(self, **params):
        response = self.client.get(url("product_list"), params)
        self.assertEqual(response.status_code, 200)
        return set(response.context["page"].object_list)

    def test_administrator_sees_active_and_inactive(self):
        self.assertEqual(self.listed(), {self.cola, self.chips, self.old})

    def test_status_filter(self):
        self.assertEqual(self.listed(status="inactive"), {self.old})
        self.assertEqual(self.listed(status="active"), {self.cola, self.chips})

    def test_search_by_name_case_insensitive(self):
        self.assertEqual(self.listed(q="potato"), {self.chips})

    def test_search_by_partial_sku(self):
        self.assertEqual(self.listed(q="cola-"), {self.cola})

    def test_search_with_no_match(self):
        response = self.client.get(url("product_list"), {"q": "zzz"})
        self.assertContains(response, "No products found.")

    def test_filter_by_category(self):
        self.assertEqual(self.listed(category=self.snacks.pk), {self.chips})
        self.assertEqual(self.listed(category=self.drinks.pk), {self.cola, self.old})

    def test_search_and_category_combined(self):
        self.assertEqual(self.listed(q="soda", category=self.drinks.pk), {self.old})

    def test_invalid_category_parameter_is_ignored(self):
        self.assertEqual(len(self.listed(category="abc")), 3)

    def test_pagination(self):
        for i in range(PRODUCTS_PER_PAGE + 5):
            make_product(f"BULK-{i:03}", category=self.snacks, name=f"Bulk {i:03}")
        total = PRODUCTS_PER_PAGE + 5 + 3
        first = self.client.get(url("product_list"))
        self.assertEqual(len(first.context["page"].object_list), PRODUCTS_PER_PAGE)
        self.assertEqual(first.context["page"].paginator.count, total)
        second = self.client.get(url("product_list"), {"page": 2})
        self.assertEqual(len(second.context["page"].object_list), total - PRODUCTS_PER_PAGE)
        # Out-of-range and junk page numbers don't error.
        self.assertEqual(self.client.get(url("product_list"), {"page": 99}).status_code, 200)
        self.assertEqual(self.client.get(url("product_list"), {"page": "x"}).status_code, 200)

    def test_pagination_links_keep_filters(self):
        for i in range(PRODUCTS_PER_PAGE + 1):
            make_product(f"BULK-{i:03}", category=self.snacks, name=f"Bulk {i:03}")
        response = self.client.get(url("product_list"), {"q": "bulk", "category": self.snacks.pk})
        self.assertContains(response, f"?q=bulk&amp;category={self.snacks.pk}&amp;page=2")

    def test_list_shows_prices_category_and_status(self):
        response = self.client.get(url("product_list"))
        self.assertContains(response, "5.00")
        self.assertContains(response, "8.50")
        self.assertContains(response, "Drinks")
        self.assertContains(response, "Inactive")


class ProductDetailTests(ProductsTestCase):
    def test_administrator_sees_detail_including_inactive(self):
        self.client.force_login(self.admin)
        response = self.client.get(url("product_detail", self.old.pk))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "OLD-1")
        self.assertContains(response, "Inactive")

    def test_missing_product_is_404(self):
        self.client.force_login(self.admin)
        for name in ("product_detail", "product_edit"):
            self.assertEqual(self.client.get(url(name, 999999)).status_code, 404)
        self.assertEqual(self.client.post(url("product_deactivate", 999999)).status_code, 404)

    def test_detail_offers_deactivation_with_confirmation(self):
        self.client.force_login(self.admin)
        response = self.client.get(url("product_detail", self.cola.pk))
        self.assertContains(response, f'action="{url("product_deactivate", self.cola.pk)}"')
        self.assertContains(response, "data-confirm=")


class ProductManagementTests(ProductsTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_create_product(self):
        response = self.client.post(url("product_create"), self.product_data())
        product = Product.objects.get(sku="LEM-1")
        self.assertRedirects(response, url("product_detail", product.pk))
        self.assertEqual(product.selling_price, Decimal("1.50"))
        self.assertEqual(product.category, self.drinks)

    def test_create_form_validation_errors(self):
        response = self.client.post(
            url("product_create"),
            self.product_data(name="", sku="bad sku", cost_price="-1", selling_price="abc"),
        )
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        self.assertEqual(set(form.errors), {"name", "sku", "cost_price", "selling_price"})
        self.assertContains(response, "invalid-feedback")
        self.assertFalse(Product.objects.filter(name="").exists())

    def test_create_rejects_duplicate_sku_any_case(self):
        response = self.client.post(url("product_create"), self.product_data(sku="cola-1"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A product with this SKU already exists.")

    def test_create_cannot_select_inactive_category(self):
        response = self.client.post(url("product_create"), self.product_data(category=self.retired.pk))
        self.assertEqual(response.status_code, 200)
        self.assertIn("category", response.context["form"].errors)
        self.assertNotIn(self.retired, response.context["form"].fields["category"].queryset)

    def test_edit_product(self):
        response = self.client.post(
            url("product_edit", self.cola.pk),
            self.product_data(name="Cola Zero", sku="COLA-1", selling_price="2.00"),
        )
        self.assertRedirects(response, url("product_detail", self.cola.pk))
        self.cola.refresh_from_db()
        self.assertEqual(self.cola.name, "Cola Zero")
        self.assertEqual(self.cola.selling_price, Decimal("2.00"))

    def test_edit_product_whose_category_was_deactivated(self):
        product = make_product("KEEP-1", category=make_category("Seasonal"))
        product.category.is_active = False
        product.category.save()
        form_page = self.client.get(url("product_edit", product.pk))
        self.assertIn(product.category, form_page.context["form"].fields["category"].queryset)
        response = self.client.post(
            url("product_edit", product.pk),
            self.product_data(sku="KEEP-1", category=product.category.pk, name="Still here"),
        )
        self.assertRedirects(response, url("product_detail", product.pk))

    def test_deactivate_product_via_post(self):
        response = self.client.post(url("product_deactivate", self.cola.pk))
        self.assertRedirects(response, url("product_detail", self.cola.pk))
        self.cola.refresh_from_db()
        self.assertFalse(self.cola.is_active)
        self.assertTrue(Product.objects.filter(pk=self.cola.pk).exists())  # not deleted

    def test_deactivate_via_get_is_rejected(self):
        response = self.client.get(url("product_deactivate", self.cola.pk))
        self.assertEqual(response.status_code, 405)
        self.cola.refresh_from_db()
        self.assertTrue(self.cola.is_active)

    def test_deactivate_requires_csrf(self):
        from django.test import Client

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(url("product_deactivate", self.cola.pk)).status_code, 403)
        self.cola.refresh_from_db()
        self.assertTrue(self.cola.is_active)

    def test_reactivate_via_edit(self):
        self.client.post(url("product_edit", self.old.pk), self.product_data(sku="OLD-1", name="Old soda"))
        self.old.refresh_from_db()
        self.assertTrue(self.old.is_active)


class CategoryManagementTests(ProductsTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_administrator_sees_all_categories_with_counts(self):
        response = self.client.get(url("category_list"))
        categories = {c.name: c for c in response.context["categories"]}
        self.assertEqual(set(categories), {"Drinks", "Snacks", "Retired"})
        self.assertEqual(categories["Drinks"].active_product_count, 1)  # Old soda is inactive

    def test_create_category(self):
        response = self.client.post(url("category_create"), {"name": "Dairy", "is_active": "on"})
        self.assertRedirects(response, url("category_list"))
        self.assertTrue(Category.objects.get(name="Dairy").is_active)

    def test_create_duplicate_category_any_case(self):
        response = self.client.post(url("category_create"), {"name": "drinks", "is_active": "on"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A category with this name already exists.")

    def test_create_category_requires_name(self):
        response = self.client.post(url("category_create"), {"name": "  "})
        self.assertEqual(response.status_code, 200)
        self.assertIn("name", response.context["form"].errors)

    def test_edit_category(self):
        response = self.client.post(
            url("category_edit", self.snacks.pk), {"name": "Snacks & Sweets", "is_active": "on"}
        )
        self.assertRedirects(response, url("category_list"))
        self.snacks.refresh_from_db()
        self.assertEqual(self.snacks.name, "Snacks & Sweets")

    def test_deactivate_category_without_active_products(self):
        # Superseded the Phase 3 test "deactivate_category_keeps_products":
        # categories with active products can no longer be deactivated
        # (see test_category_deactivation.py). Inactive products are kept.
        self.cola.is_active = False
        self.cola.save()
        response = self.client.post(url("category_deactivate", self.drinks.pk))
        self.assertRedirects(response, url("category_list"))
        self.drinks.refresh_from_db()
        self.assertFalse(self.drinks.is_active)
        self.assertEqual(self.drinks.products.count(), 2)

    def test_deactivate_category_via_get_is_rejected(self):
        self.assertEqual(self.client.get(url("category_deactivate", self.drinks.pk)).status_code, 405)
        self.drinks.refresh_from_db()
        self.assertTrue(self.drinks.is_active)

    def test_missing_category_is_404(self):
        self.assertEqual(self.client.get(url("category_edit", 999999)).status_code, 404)
        self.assertEqual(self.client.post(url("category_deactivate", 999999)).status_code, 404)


class LandingPageLinksTests(ProductsTestCase):
    def test_links_shown_to_roles_with_view_permission(self):
        for user in (self.admin, self.seller):
            self.client.force_login(user)
            self.assertContains(self.client.get("/"), url("product_list"))

    def test_links_hidden_without_permission(self):
        self.client.force_login(self.no_role)
        self.assertNotContains(self.client.get("/"), url("product_list"))
