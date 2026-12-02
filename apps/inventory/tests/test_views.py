from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockMovement
from apps.inventory.services import Adjustment, adjust_stock
from apps.inventory.views import MOVEMENTS_PER_PAGE, PER_PAGE
from apps.products.models import Product
from apps.products.tests.factories import make_category
from apps.sales.tests.factories import add_stock, make_product, make_sale, stock_of

LIST = reverse("inventory:stock_list")


def detail(product):
    return reverse("inventory:stock_detail", args=[product.pk])


def adjust_url(product):
    return reverse("inventory:stock_adjust", args=[product.pk])


class InventoryViewTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.drinks = make_category("Drinks")
        cls.snacks = make_category("Snacks")
        # In stock (20 > 10), low (3 <= 5), out (0, no balance row ever).
        cls.cola = make_product("COLA-1", name="Cola", category=cls.drinks,
                                cost_price=Decimal("13.37"), low_stock_threshold=10)
        cls.juice = make_product("JUICE-9", name="Orange Juice", category=cls.drinks,
                                 cost_price=Decimal("13.37"), low_stock_threshold=5)
        cls.chips = make_product("CHIP-1", name="Chips", category=cls.snacks,
                                 cost_price=Decimal("13.37"))
        cls.retired = make_product("OLD-1", name="Retired Tea", category=cls.drinks, is_active=False)
        add_stock(cls.cola, 20, cls.admin)
        add_stock(cls.juice, 3, cls.admin)

    def login(self, user):
        self.client.force_login(user)


class StockListTests(InventoryViewTestCase):
    def names(self, response):
        return [p.name for p in response.context["page"].object_list]

    def test_both_roles_see_active_products_with_stock(self):
        for user in (self.admin, self.seller):
            with self.subTest(user=user.username):
                self.login(user)
                response = self.client.get(LIST)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.names(response), ["Chips", "Cola", "Orange Juice"])
                self.assertNotContains(response, "Retired Tea")  # inactive
                self.assertNotContains(response, "13.37")  # never cost prices
                rows = {p.sku: (p.stock_quantity, p.low_stock_threshold, p.stock_status)
                        for p in response.context["page"].object_list}
                self.assertEqual(rows, {"COLA-1": (20, 10, "in_stock"),
                                        "JUICE-9": (3, 5, "low_stock"),
                                        "CHIP-1": (0, 10, "out_of_stock")})
                for text in ("In stock", "Low stock", "Out of stock", "Drinks", "Snacks"):
                    self.assertContains(response, text)

    def test_product_without_balance_shows_zero(self):
        self.login(self.seller)
        response = self.client.get(LIST, {"q": "CHIP-1"})
        self.assertEqual(self.names(response), ["Chips"])
        self.assertContains(response, '<td class="text-end">0</td>', html=True)
        self.assertContains(response, "Out of stock")

    def test_anonymous_and_no_role(self):
        response = self.client.get(LIST)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
        self.login(self.no_role)
        self.assertEqual(self.client.get(LIST).status_code, 403)

    def test_search_by_name_and_sku(self):
        self.login(self.seller)
        for query, expected in (("cola", ["Cola"]), ("juice-9", ["Orange Juice"]),
                                ("  ORANGE ", ["Orange Juice"]), ("nothing", []),
                                ("tea", [])):  # inactive never found
            with self.subTest(query=query):
                self.assertEqual(self.names(self.client.get(LIST, {"q": query})), expected)

    def test_filter_by_category(self):
        self.login(self.seller)
        self.assertEqual(self.names(self.client.get(LIST, {"category": self.snacks.pk})), ["Chips"])
        self.assertEqual(self.names(self.client.get(LIST, {"category": self.drinks.pk})),
                         ["Cola", "Orange Juice"])
        self.assertEqual(len(self.names(self.client.get(LIST, {"category": "abc"}))), 3)

    def test_filter_by_stock_status(self):
        self.login(self.seller)
        for status, expected in (("in_stock", ["Cola"]), ("low_stock", ["Orange Juice"]),
                                 ("out_of_stock", ["Chips"]),
                                 ("bogus", ["Chips", "Cola", "Orange Juice"])):
            with self.subTest(status=status):
                response = self.client.get(LIST, {"status": status})
                self.assertEqual(self.names(response), expected)

    def test_filters_combine(self):
        self.login(self.admin)
        response = self.client.get(LIST, {"category": self.drinks.pk, "status": "low_stock",
                                          "q": "juice"})
        self.assertEqual(self.names(response), ["Orange Juice"])
        response = self.client.get(LIST, {"category": self.snacks.pk, "status": "in_stock"})
        self.assertEqual(self.names(response), [])
        self.assertContains(response, "No products found.")

    def test_category_choices_only_with_active_products(self):
        make_category("Empty")
        self.login(self.seller)
        names = [c.name for c in self.client.get(LIST).context["categories"]]
        self.assertEqual(names, ["Drinks", "Snacks"])

    def test_pagination_keeps_filters(self):
        for i in range(PER_PAGE + 2):
            make_product(f"BULK-{i:02d}", name=f"Bulk {i:02d}", category=self.snacks)
        self.login(self.seller)
        response = self.client.get(LIST, {"category": self.snacks.pk})
        self.assertEqual(len(response.context["page"].object_list), PER_PAGE)
        self.assertContains(response, f"?category={self.snacks.pk}&amp;page=2")
        page2 = self.client.get(LIST, {"category": self.snacks.pk, "page": 2})
        self.assertEqual(len(page2.context["page"].object_list), 3)  # 23 snacks incl. Chips
        self.assertEqual(self.client.get(LIST, {"page": "999"}).status_code, 200)

    def test_query_count_does_not_grow_with_products(self):
        self.login(self.admin)
        with CaptureQueriesContext(connection) as before:
            self.client.get(LIST)
        for i in range(10):
            product = make_product(f"MORE-{i}", category=make_category(f"Cat {i}"))
            add_stock(product, i + 1, self.admin)
        with self.assertNumQueries(len(before.captured_queries)):
            response = self.client.get(LIST)
        self.assertEqual(len(response.context["page"].object_list), 13)

    def test_adjust_buttons_only_for_administrators(self):
        self.login(self.seller)
        self.assertNotContains(self.client.get(LIST), adjust_url(self.cola))
        self.login(self.admin)
        self.assertContains(self.client.get(LIST), adjust_url(self.cola))

    def test_navigation_link(self):
        for user in (self.admin, self.seller):
            with self.subTest(user=user.username):
                self.login(user)
                response = self.client.get(reverse("products:product_list"))
                self.assertContains(response, f'href="{LIST}"')


class StockDetailTests(InventoryViewTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.sale = make_sale(cls.admin, lines=[(cls.cola, 4)], confirm=True)
        adjust_stock(product=cls.cola, direction=Adjustment.DECREASE, quantity=2,
                     reason="Broken bottles", user=cls.admin)
        cls.purchase = cls.cola.purchase_order_items.get().purchase_order

    def test_sales_employee_sees_stock_but_not_ledger(self):
        self.login(self.seller)
        response = self.client.get(detail(self.cola))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["product"].stock_quantity, 14)
        self.assertContains(response, "Low-stock threshold")
        self.assertContains(response, "In stock")
        self.assertFalse(response.context["show_ledger"])
        self.assertNotIn("movements", response.context)
        for hidden in ("Stock movements", "Broken bottles", self.purchase.number, self.sale.number,
                       "admin1", "13.37", adjust_url(self.cola)):
            self.assertNotContains(response, hidden)

    def test_sales_employee_cannot_reach_ledger_by_url_tricks(self):
        self.login(self.seller)
        for params in ({"page": 1}, {"page": 2}, {"show_ledger": 1}, {"movements": 1}):
            with self.subTest(params=params):
                response = self.client.get(detail(self.cola), params)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, "Broken bottles")
                self.assertNotContains(response, self.purchase.number)
        # The ledger in the Django admin and the purchasing screens stay closed too.
        self.assertEqual(self.client.get("/admin/inventory/stockmovement/").status_code, 302)
        self.assertEqual(self.client.get(
            reverse("purchasing:purchase_order_detail", args=[self.purchase.pk])).status_code, 403)

    def test_administrator_sees_movement_history_newest_first(self):
        self.login(self.admin)
        response = self.client.get(detail(self.cola))
        self.assertEqual(response.status_code, 200)
        movements = list(response.context["movements"].object_list)
        self.assertEqual([m.movement_type for m in movements],
                         ["adjustment_out", "sale", "purchase_receipt"])
        self.assertContains(response, "Adjustment (decrease)")
        self.assertContains(response, "Broken bottles")
        self.assertContains(response, "Incoming")
        self.assertContains(response, "Outgoing")
        self.assertContains(response, "admin1")
        self.assertContains(response, reverse("purchasing:purchase_order_detail", args=[self.purchase.pk]))
        self.assertContains(response, reverse("sales:sales_order_detail", args=[self.sale.pk]))
        self.assertContains(response, adjust_url(self.cola))
        self.assertNotContains(response, "13.37")

    def test_ledger_only_lists_this_product(self):
        self.login(self.admin)
        movements = self.client.get(detail(self.juice)).context["movements"].object_list
        self.assertEqual([m.product_id for m in movements], [self.juice.pk])

    def test_product_without_movements(self):
        self.login(self.admin)
        response = self.client.get(detail(self.chips))
        self.assertEqual(response.context["product"].stock_quantity, 0)
        self.assertContains(response, "Out of stock")
        self.assertContains(response, "No stock movements yet.")

    def test_movement_history_is_paginated_without_n_plus_one(self):
        self.login(self.admin)
        with CaptureQueriesContext(connection) as one_movement:
            self.client.get(detail(self.juice))
        for _ in range(MOVEMENTS_PER_PAGE + 5):
            adjust_stock(product=self.chips, direction=Adjustment.INCREASE, quantity=1,
                         reason="Count", user=self.admin)
        with self.assertNumQueries(len(one_movement.captured_queries)):
            response = self.client.get(detail(self.chips))
        self.assertEqual(len(response.context["movements"].object_list), MOVEMENTS_PER_PAGE)
        self.assertEqual(len(self.client.get(detail(self.chips), {"page": 2})
                             .context["movements"].object_list), 5)

    def test_inactive_products(self):
        self.login(self.seller)
        self.assertEqual(self.client.get(detail(self.retired)).status_code, 404)
        self.login(self.admin)
        response = self.client.get(detail(self.retired))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Inactive product")

    def test_missing_product_and_access(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse("inventory:stock_detail", args=[999999])).status_code, 404)
        self.login(self.no_role)
        self.assertEqual(self.client.get(detail(self.cola)).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(detail(self.cola)).status_code, 302)

    def test_product_page_links_to_stock_detail(self):
        self.login(self.seller)
        response = self.client.get(reverse("products:product_detail", args=[self.cola.pk]))
        self.assertContains(response, detail(self.cola))


class StockAdjustViewTests(InventoryViewTestCase):
    def post(self, product=None, **overrides):
        product = product or self.cola
        data = {"direction": "increase", "quantity": "5", "reason": "Stock count",
                "expected_quantity": str(stock_of(product))}
        data.update(overrides)
        return self.client.post(adjust_url(product), data)

    def test_form_shows_current_stock(self):
        self.login(self.admin)
        response = self.client.get(adjust_url(self.juice))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Current quantity")
        self.assertContains(response, "Low stock")
        self.assertEqual(response.context["form"]["expected_quantity"].value(), 3)
        self.assertContains(response, 'name="reason"')
        self.assertNotContains(response, "13.37")

    def test_increase(self):
        self.login(self.admin)
        response = self.post(quantity="5", reason="Found during count")
        self.assertRedirects(response, detail(self.cola), fetch_redirect_response=False)
        self.assertEqual(stock_of(self.cola), 25)
        movement = StockMovement.objects.filter(product=self.cola).first()  # newest
        self.assertEqual((movement.movement_type, movement.quantity, movement.notes, movement.created_by),
                         ("adjustment_in", 5, "Found during count", self.admin))
        page = self.client.get(response.url)
        self.assertContains(page, "increased by 5: 20 → 25")  # resulting stock shown

    def test_decrease(self):
        self.login(self.admin)
        response = self.post(product=self.juice, direction="decrease", quantity="3", reason="Expired")
        self.assertRedirects(response, detail(self.juice), fetch_redirect_response=False)
        self.assertEqual(stock_of(self.juice), 0)
        movement = StockMovement.objects.filter(product=self.juice).first()
        self.assertEqual((movement.movement_type, movement.quantity, movement.created_by),
                         ("adjustment_out", 3, self.admin))
        self.assertContains(self.client.get(response.url), "decreased by 3: 3 → 0")

    def test_increase_product_without_balance(self):
        self.login(self.admin)
        self.assertRedirects(self.post(product=self.chips, quantity="7"), detail(self.chips))
        self.assertEqual(stock_of(self.chips), 7)

    def assertRejected(self, response, message, field=None):
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        errors = form.errors.get(field or "__all__", [])
        self.assertTrue(any(message in e for e in errors), (message, form.errors))
        self.assertEqual(stock_of(self.cola), 20)
        self.assertEqual(StockMovement.objects.filter(movement_type__startswith="adjustment").count(), 0)

    def test_reason_required(self):
        self.login(self.admin)
        self.assertRejected(self.post(reason=""), "required", field="reason")
        self.assertRejected(self.post(reason="    "), "required", field="reason")

    def test_invalid_quantities(self):
        self.login(self.admin)
        for quantity in ("0", "-3", "1.5", "abc", ""):
            with self.subTest(quantity=quantity):
                response = self.post(quantity=quantity)
                self.assertEqual(response.status_code, 200)
                self.assertIn("quantity", response.context["form"].errors)
                self.assertEqual(stock_of(self.cola), 20)

    def test_invalid_direction(self):
        self.login(self.admin)
        self.assertRejected(self.post(direction="set"), "Select a valid choice", field="direction")

    def test_insufficient_stock(self):
        self.login(self.admin)
        response = self.post(direction="decrease", quantity="21")
        self.assertRejected(response, "only 20 in stock; 21 needed")
        self.assertContains(response, "only 20 in stock")

    def test_stale_review_is_refused_and_refreshed(self):
        self.login(self.admin)
        make_sale(self.admin, lines=[(self.cola, 5)], confirm=True)  # 20 -> 15 after the form loaded
        response = self.post(direction="decrease", quantity="2", expected_quantity="20")
        self.assertEqual(response.status_code, 200)
        self.assertIn("changed from 20 to 15", str(response.context["form"].non_field_errors()))
        self.assertEqual(stock_of(self.cola), 15)
        self.assertEqual(response.context["product"].stock_quantity, 15)
        self.assertEqual(str(response.context["form"]["expected_quantity"].value()), "15")
        # Resubmitting against the fresh figure works.
        self.assertRedirects(self.post(direction="decrease", quantity="2"), detail(self.cola))
        self.assertEqual(stock_of(self.cola), 13)

    def test_sales_employee_cannot_adjust(self):
        self.login(self.seller)
        self.assertEqual(self.client.get(adjust_url(self.cola)).status_code, 403)
        for direction in ("increase", "decrease"):
            with self.subTest(direction=direction):
                self.assertEqual(self.post(direction=direction, quantity="1").status_code, 403)
        self.assertEqual(stock_of(self.cola), 20)
        self.assertEqual(StockMovement.objects.filter(product=self.cola).count(), 1)

    def test_anonymous_and_no_role(self):
        response = self.post()
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)
        self.login(self.no_role)
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(stock_of(self.cola), 20)

    def test_missing_product(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse("inventory:stock_adjust", args=[999999])).status_code, 404)

    def test_product_fields_unchanged(self):
        self.login(self.admin)
        before = Product.objects.values().get(pk=self.cola.pk)
        self.post(quantity="5", low_stock_threshold="1", cost_price="0", is_active="")
        self.assertEqual(Product.objects.values().get(pk=self.cola.pk), before)
        self.assertEqual(stock_of(self.cola), 25)
