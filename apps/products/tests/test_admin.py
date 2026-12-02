from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.models import User
from apps.accounts.tests.helpers import make_user
from apps.products.models import Product

from .factories import make_category, make_product

PRODUCTS = "/admin/products/product/"
CATEGORIES = "/admin/products/category/"


class ProductsAdminTests(TestCase):
    def setUp(self):
        self.admin = make_user("admin1", role=ADMINISTRATOR)
        self.client.force_login(self.admin)
        self.product = make_product("ADM-1")

    def test_administrator_can_list_add_and_change(self):
        for path in (PRODUCTS, f"{PRODUCTS}add/", f"{PRODUCTS}{self.product.pk}/change/",
                     CATEGORIES, f"{CATEGORIES}add/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_administrator_cannot_delete(self):
        self.assertEqual(self.client.get(f"{PRODUCTS}{self.product.pk}/delete/").status_code, 403)
        self.assertEqual(
            self.client.get(f"{CATEGORIES}{self.product.category.pk}/delete/").status_code, 403
        )
        self.assertNotContains(self.client.get(PRODUCTS), "delete_selected")

    def test_deactivate_action(self):
        response = self.client.post(
            PRODUCTS, {"action": "deactivate", "_selected_action": [self.product.pk]}
        )
        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_active)

    def test_admin_rejects_inactive_category_for_new_product(self):
        retired = make_category("Retired", is_active=False)
        response = self.client.post(
            f"{PRODUCTS}add/",
            {"name": "X", "sku": "X-1", "category": retired.pk, "cost_price": "1",
             "selling_price": "2", "low_stock_threshold": "10", "is_active": "on"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Product.objects.filter(sku="X-1").exists())

    def test_user_admin_protection_unchanged(self):
        page = self.client.get(f"/admin/accounts/user/{self.admin.pk}/change/")
        self.assertNotContains(page, 'name="is_superuser"')
        self.assertNotContains(page, 'name="user_permissions"')
        root = User.objects.create_superuser("root", "root@example.com", "x-Test-pass-1!")
        self.assertNotEqual(self.client.get(f"/admin/accounts/user/{root.pk}/change/").status_code, 200)
