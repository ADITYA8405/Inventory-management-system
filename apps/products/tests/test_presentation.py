"""Cost price visibility, money formatting and form error presentation."""

from decimal import Decimal

from django.template import Context, Template
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.products.forms import CategoryForm, ProductForm
from apps.products.templatetags.money import format_inr

from .factories import make_category, make_product

# Distinctive values so assertions can't match anything else on the page.
COST = Decimal("123456.78")
SELLING = Decimal("234567.89")


class CostPriceVisibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.product = make_product(
            "GOLD-1", category=make_category("Jewellery"), cost_price=COST, selling_price=SELLING
        )
        cls.pages = (
            reverse("products:product_list"),
            reverse("products:product_detail", args=[cls.product.pk]),
        )

    def test_administrator_sees_cost_and_selling_price(self):
        self.client.force_login(self.admin)
        for path in self.pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertTrue(response.context["show_cost_price"])
                self.assertContains(response, "Cost price")
                self.assertContains(response, "₹1,23,456.78")
                self.assertContains(response, "₹2,34,567.89")

    def test_sales_employee_sees_selling_price_only(self):
        self.client.force_login(self.seller)
        for path in self.pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["show_cost_price"])
                self.assertContains(response, "₹2,34,567.89")
                self.assertNotContains(response, "Cost price")
                for leaked in ("123456.78", "1,23,456.78", "123,456.78"):
                    self.assertNotContains(response, leaked)

    def test_sales_employee_cannot_reach_other_cost_price_screens(self):
        self.client.force_login(self.seller)
        for path in (
            reverse("products:product_create"),
            reverse("products:product_edit", args=[self.product.pk]),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        response = self.client.get(f"/admin/products/product/{self.product.pk}/change/")
        self.assertNotEqual(response.status_code, 200)
        self.assertNotContains(response, "123456.78", status_code=response.status_code)


class InrFormattingTests(SimpleTestCase):
    def test_indian_grouping_and_two_decimals(self):
        cases = {
            Decimal("0"): "₹0.00",
            Decimal("8.5"): "₹8.50",
            Decimal("999.99"): "₹999.99",
            Decimal("1000"): "₹1,000.00",
            Decimal("100000"): "₹1,00,000.00",
            Decimal("12345678.90"): "₹1,23,45,678.90",
            Decimal("9999999999.99"): "₹9,99,99,99,999.99",
            Decimal("-1500.5"): "-₹1,500.50",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(format_inr(value), expected)

    def test_rounds_half_up_without_floats(self):
        self.assertEqual(format_inr(Decimal("0.005")), "₹0.01")
        self.assertEqual(format_inr("2.675"), "₹2.68")  # float would give 2.67

    def test_empty_and_invalid_values(self):
        self.assertEqual(format_inr(None), "")
        self.assertEqual(format_inr(""), "")
        self.assertEqual(format_inr("abc"), "abc")

    def test_template_filter_leaves_value_unchanged(self):
        value = Decimal("1234.5")
        rendered = Template("{% load money %}{{ v|inr }}").render(Context({"v": value}))
        self.assertEqual(rendered, "₹1,234.50")
        self.assertEqual(value, Decimal("1234.5"))


class FormErrorPresentationTests(TestCase):
    def test_product_form_marks_only_invalid_fields(self):
        form = ProductForm(data={"name": "", "sku": "bad sku", "cost_price": "-1",
                                 "selling_price": "abc", "low_stock_threshold": "5"})
        self.assertFalse(form.is_valid())
        for name in ("name", "sku", "category", "cost_price", "selling_price"):
            with self.subTest(field=name):
                self.assertIn("is-invalid", str(form[name]))
                self.assertIn('aria-invalid="true"', str(form[name]))
        self.assertNotIn("is-invalid", str(form["low_stock_threshold"]))

    def test_category_form_marks_invalid_fields(self):
        form = CategoryForm(data={"name": "  "})
        self.assertFalse(form.is_valid())
        self.assertIn("form-control is-invalid", str(form["name"]))
        self.assertNotIn("is-invalid", str(form["description"]))

    def test_rendered_page_shows_red_border_and_messages(self):
        self.client.force_login(make_user("admin1", role=ADMINISTRATOR))
        response = self.client.post(reverse("products:category_create"), {"name": ""})
        self.assertContains(response, "is-invalid")
        self.assertContains(response, 'id="id_name_error"')
        self.assertContains(response, "invalid-feedback")
        self.assertContains(response, "This field is required.")

    def test_valid_bound_form_has_no_invalid_marker(self):
        form = CategoryForm(data={"name": "Dairy", "is_active": "on"})
        self.assertTrue(form.is_valid())
        self.assertNotIn("is-invalid", str(form["name"]))
