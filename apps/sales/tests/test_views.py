from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockMovement
from apps.sales.models import SalesOrder
from apps.sales.views import PER_PAGE

from .factories import add_stock, make_customer, make_product, make_sale, stock_of

S = SalesOrder.Status


def url(name, *args):
    return reverse(f"sales:sales_order_{name}", args=args)


def items_data(rows=(), existing=0, total=None):
    rows = list(rows)
    data = {
        "items-TOTAL_FORMS": str(total if total is not None else max(len(rows), 1)),
        "items-INITIAL_FORMS": str(existing),
        "items-MIN_NUM_FORMS": "0",
        "items-MAX_NUM_FORMS": "1000",
    }
    for i, row in enumerate(rows):
        for key, value in row.items():
            if value is not None:
                data[f"items-{i}-{key}"] = value
    return data


class SalesViewTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.other_seller = make_user("seller2", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.customer = make_customer("Asha Patel")
        cls.cola = make_product("COLA-1", name="Cola", selling_price=Decimal("20.00"),
                                cost_price=Decimal("13.37"))
        cls.chips = make_product("CHIP-1", name="Chips", selling_price=Decimal("5.00"),
                                 cost_price=Decimal("2.71"))
        add_stock(cls.cola, 10, cls.admin)
        add_stock(cls.chips, 4, cls.admin)

    def order_data(self, customer="", **overrides):
        data = {"customer": customer, "order_date": "2026-11-29", "notes": ""}
        data.update(overrides)
        return data


class AccessTests(SalesViewTestCase):
    def setUp(self):
        self.theirs = make_sale(self.other_seller, lines=[(self.cola, 1)])
        self.theirs_confirmed = make_sale(self.other_seller, lines=[(self.chips, 1)], confirm=True)

    def test_anonymous_redirected_to_login(self):
        pk = self.theirs.pk
        for method, path in (("get", url("list")), ("get", url("create")), ("get", url("detail", pk)),
                             ("get", url("edit", pk)), ("post", url("create")),
                             ("post", url("confirm", pk)), ("post", url("cancel", pk))):
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(path)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(response.url.startswith(f"/accounts/login/?next={path}"))

    def test_no_role_gets_403(self):
        self.client.force_login(self.no_role)
        pk = self.theirs.pk
        for method, path in (("get", url("list")), ("get", url("create")), ("get", url("detail", pk)),
                             ("get", url("edit", pk)), ("post", url("confirm", pk)),
                             ("post", url("cancel", pk))):
            with self.subTest(method=method, path=path):
                self.assertEqual(getattr(self.client, method)(path).status_code, 403)

    def test_seller_cannot_see_or_touch_another_sellers_orders(self):
        self.client.force_login(self.seller)
        listing = self.client.get(url("list"))
        self.assertEqual(list(listing.context["page"].object_list), [])
        self.assertNotContains(listing, self.theirs.number)
        for order in (self.theirs, self.theirs_confirmed):
            for method, name in (("get", "detail"), ("get", "edit"), ("post", "edit"),
                                 ("post", "confirm"), ("post", "cancel")):
                with self.subTest(order=order.number, method=method, view=name):
                    response = getattr(self.client, method)(url(name, order.pk),
                                                            {"customer": "", "order_date": "2026-11-29"})
                    self.assertEqual(response.status_code, 404)
        self.theirs.refresh_from_db()
        self.theirs_confirmed.refresh_from_db()
        self.assertEqual((self.theirs.status, self.theirs_confirmed.status), (S.DRAFT, S.CONFIRMED))
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (10, 3))
        self.assertFalse(self.client.get(url("list"), {"q": self.theirs.number}).context["page"].object_list)

    def test_seller_cannot_cancel_own_confirmed_sale(self):
        mine = make_sale(self.seller, lines=[(self.cola, 2)], confirm=True)
        self.client.force_login(self.seller)
        self.assertNotContains(self.client.get(url("detail", mine.pk)), url("cancel", mine.pk))
        self.assertEqual(self.client.post(url("cancel", mine.pk)).status_code, 403)
        mine.refresh_from_db()
        self.assertEqual(mine.status, S.CONFIRMED)
        self.assertEqual(stock_of(self.cola), 8)

    def test_admin_sees_everything(self):
        self.client.force_login(self.admin)
        response = self.client.get(url("list"))
        self.assertEqual(set(response.context["page"].object_list), {self.theirs, self.theirs_confirmed})
        self.assertContains(response, "seller2")
        self.assertEqual(self.client.get(url("detail", self.theirs.pk)).status_code, 200)

    def test_missing_order_404(self):
        self.client.force_login(self.admin)
        for method, name in (("get", "detail"), ("get", "edit"), ("post", "confirm"), ("post", "cancel")):
            with self.subTest(view=name):
                self.assertEqual(getattr(self.client, method)(url(name, 999999)).status_code, 404)

    def test_state_changes_are_post_only_and_csrf_protected(self):
        self.client.force_login(self.admin)
        for name in ("confirm", "cancel"):
            self.assertEqual(self.client.get(url(name, self.theirs.pk)).status_code, 405)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(url("confirm", self.theirs.pk)).status_code, 403)
        self.assertEqual(client.post(url("cancel", self.theirs_confirmed.pk)).status_code, 403)
        self.theirs.refresh_from_db()
        self.assertEqual(self.theirs.status, S.DRAFT)

    def test_navigation(self):
        for user, sees_sales in ((self.seller, True), (self.admin, True), (self.no_role, False)):
            self.client.force_login(user)
            response = self.client.get("/")
            with self.subTest(user=user.username):
                if sees_sales:
                    self.assertContains(response, url("list"))
                else:
                    self.assertNotContains(response, url("list"))


class SellerWorkflowTests(SalesViewTestCase):
    def setUp(self):
        self.client.force_login(self.seller)

    def test_create_walk_in_draft_with_snapshot_prices(self):
        form_page = self.client.get(url("create"))
        self.assertContains(form_page, "Walk-in customer")
        self.assertContains(form_page, "10 in stock")
        self.assertContains(form_page, 'data-price="20.00"')
        self.assertNotContains(form_page, "13.37")  # cost price never shown
        data = self.order_data(notes="Counter sale")
        data.update(items_data([{"product": self.cola.pk, "quantity": "2"},
                                {"product": self.chips.pk, "quantity": "3"}], total=3))
        response = self.client.post(url("create"), data)
        order = SalesOrder.objects.get()
        self.assertRedirects(response, url("detail", order.pk))
        self.assertEqual((order.status, order.customer, order.created_by), (S.DRAFT, None, self.seller))
        self.assertEqual(dict(order.items.values_list("product__sku", "unit_price")),
                         {"COLA-1": Decimal("20.00"), "CHIP-1": Decimal("5.00")})
        self.assertEqual((stock_of(self.cola), stock_of(self.chips)), (10, 4))  # draft: no change
        detail = self.client.get(url("detail", order.pk))
        self.assertContains(detail, "₹55.00")
        self.assertContains(detail, "Walk-in customer")
        self.assertNotContains(detail, "13.37")
        self.assertNotContains(detail, "2.71")

    def test_create_for_customer(self):
        data = self.order_data(customer=self.customer.pk)
        data.update(items_data([{"product": self.cola.pk, "quantity": "1"}]))
        self.client.post(url("create"), data)
        self.assertEqual(SalesOrder.objects.get().customer, self.customer)

    def test_unit_price_cannot_be_posted(self):
        data = self.order_data()
        data.update(items_data([{"product": self.cola.pk, "quantity": "1", "unit_price": "0.01"}]))
        self.client.post(url("create"), data)
        self.assertEqual(SalesOrder.objects.get().items.get().unit_price, Decimal("20.00"))

    def test_create_validation_errors(self):
        gone = make_product("GONE-1", is_active=False)
        data = self.order_data(customer=make_customer("Gone", is_active=False).pk)
        data.update(items_data([{"product": gone.pk, "quantity": "1"},
                                {"product": self.cola.pk, "quantity": "0"}]))
        response = self.client.post(url("create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("customer", response.context["form"].errors)
        forms = response.context["formset"].forms
        self.assertIn("product", forms[0].errors)
        self.assertIn("quantity", forms[1].errors)
        self.assertContains(response, "is-invalid")
        data = self.order_data()
        data.update(items_data([{"product": self.cola.pk, "quantity": "1"},
                                {"product": self.cola.pk, "quantity": "2"}]))
        response = self.client.post(url("create"), data)
        self.assertContains(response, "Each product can appear only once on a sales order.")
        self.assertFalse(SalesOrder.objects.exists())

    def test_edit_own_draft_resnapshots_changed_lines(self):
        order = make_sale(self.seller, lines=[(self.cola, 1)])
        line = order.items.get()
        self.cola.selling_price = Decimal("25.00")
        self.cola.save()
        data = self.order_data(customer=self.customer.pk)
        data.update(items_data([{"id": line.pk, "product": self.cola.pk, "quantity": "2"},
                                {"product": self.chips.pk, "quantity": "1"}], existing=1, total=3))
        response = self.client.post(url("edit", order.pk), data)
        self.assertRedirects(response, url("detail", order.pk))
        line.refresh_from_db()
        self.assertEqual((line.quantity, line.unit_price), (2, Decimal("25.00")))
        self.assertEqual(order.items.count(), 2)

        # Remove a line.
        lines = list(order.items.order_by("pk"))
        data = self.order_data(customer=self.customer.pk)
        data.update(items_data([
            {"id": lines[0].pk, "product": self.cola.pk, "quantity": "2"},
            {"id": lines[1].pk, "product": self.chips.pk, "quantity": "1", "DELETE": "on"},
        ], existing=2, total=2))
        self.client.post(url("edit", order.pk), data)
        self.assertEqual(list(order.items.values_list("product__sku", flat=True)), ["COLA-1"])

    def test_draft_with_since_deactivated_product_must_remove_it(self):
        order = make_sale(self.seller, lines=[(self.cola, 1), (self.chips, 1)])
        self.chips.is_active = False
        self.chips.save()
        lines = {i.product_id: i for i in order.items.all()}
        detail = self.client.get(url("detail", order.pk))
        self.assertContains(detail, "Inactive: remove before confirming")
        base = self.order_data()
        rows = [{"id": lines[self.cola.pk].pk, "product": self.cola.pk, "quantity": "1"},
                {"id": lines[self.chips.pk].pk, "product": self.chips.pk, "quantity": "1"}]
        response = self.client.post(url("edit", order.pk), {**base, **items_data(rows, existing=2)})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "inactive and can&#x27;t be sold")
        rows[1]["DELETE"] = "on"
        response = self.client.post(url("edit", order.pk), {**base, **items_data(rows, existing=2)})
        self.assertRedirects(response, url("detail", order.pk))
        self.assertEqual(order.items.count(), 1)

    def test_confirm_own_draft(self):
        order = make_sale(self.seller, lines=[(self.cola, 4)])
        detail = self.client.get(url("detail", order.pk))
        self.assertContains(detail, url("confirm", order.pk))
        self.assertContains(detail, "data-confirm=")
        response = self.client.post(url("confirm", order.pk), follow=True)
        self.assertRedirects(response, url("detail", order.pk))
        self.assertContains(response, "confirmed. Stock has been deducted.")
        self.assertContains(response, "Stock movements")
        self.assertEqual(stock_of(self.cola), 6)
        self.assertNotContains(response, url("edit", order.pk))

    def test_confirm_insufficient_stock_shows_error(self):
        order = make_sale(self.seller, lines=[(self.chips, 5)])
        detail = self.client.get(url("detail", order.pk))
        self.assertContains(detail, "Short")
        response = self.client.post(url("confirm", order.pk), follow=True)
        self.assertContains(response, "only 4 in stock; 5 needed")
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)
        self.assertEqual(stock_of(self.chips), 4)

    def test_confirmed_order_cannot_be_edited_or_reconfirmed(self):
        order = make_sale(self.seller, lines=[(self.cola, 2)], confirm=True)
        line = order.items.get()
        self.assertRedirects(self.client.get(url("edit", order.pk)), url("detail", order.pk))
        data = self.order_data()
        data.update(items_data([{"id": line.pk, "product": self.cola.pk, "quantity": "9"}], existing=1))
        response = self.client.post(url("edit", order.pk), data, follow=True)
        self.assertContains(response, "can no longer be edited")
        line.refresh_from_db()
        self.assertEqual(line.quantity, 2)
        response = self.client.post(url("confirm", order.pk), follow=True)
        self.assertContains(response, "Only draft sales orders can be confirmed.")
        self.assertEqual(stock_of(self.cola), 8)
        self.assertEqual(StockMovement.objects.filter(movement_type="sale").count(), 1)

    def test_cancel_own_draft(self):
        order = make_sale(self.seller, lines=[(self.cola, 2)])
        response = self.client.post(url("cancel", order.pk), follow=True)
        self.assertContains(response, "cancelled.")
        order.refresh_from_db()
        self.assertEqual(order.status, S.CANCELLED)
        self.assertEqual(stock_of(self.cola), 10)

    def test_seller_product_pages_show_stock_not_cost(self):
        for path in (reverse("products:product_list"),
                     reverse("products:product_detail", args=[self.cola.pk])):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, "In stock")
                self.assertEqual(response.context.get("show_cost_price"), False)
                self.assertNotContains(response, "13.37")


class AdminWorkflowTests(SalesViewTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_admin_edits_and_confirms_sellers_draft(self):
        order = make_sale(self.seller, lines=[(self.cola, 1)])
        data = self.order_data()
        data.update(items_data([{"id": order.items.get().pk, "product": self.cola.pk, "quantity": "3"}],
                               existing=1))
        self.assertRedirects(self.client.post(url("edit", order.pk), data), url("detail", order.pk))
        self.client.post(url("confirm", order.pk))
        order.refresh_from_db()
        self.assertEqual((order.status, order.created_by, order.confirmed_by),
                         (S.CONFIRMED, self.seller, self.admin))
        self.assertEqual(stock_of(self.cola), 7)

    def test_admin_cancels_confirmed_sale_restoring_stock(self):
        order = make_sale(self.seller, lines=[(self.cola, 4)], confirm=True)
        detail = self.client.get(url("detail", order.pk))
        self.assertContains(detail, "Cancel sale")
        response = self.client.post(url("cancel", order.pk), {"reason": "Wrong items"}, follow=True)
        self.assertContains(response, "Stock has been restored.")
        self.assertEqual(stock_of(self.cola), 10)
        response = self.client.post(url("cancel", order.pk), follow=True)
        self.assertContains(response, "already cancelled")
        self.assertEqual(stock_of(self.cola), 10)
        self.assertEqual(StockMovement.objects.filter(movement_type="sale_cancellation").count(), 1)


class ListTests(SalesViewTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        self.walk_in = make_sale(self.seller, lines=[(self.cola, 2), (self.chips, 1)])
        self.for_customer = make_sale(self.admin, customer=self.customer, lines=[(self.cola, 1)],
                                      confirm=True)

    def test_totals_and_status(self):
        response = self.client.get(url("list"))
        orders = {o.pk: o for o in response.context["page"].object_list}
        self.assertEqual(orders[self.walk_in.pk].order_total, Decimal("45.00"))
        self.assertContains(response, "₹45.00")
        self.assertContains(response, "Confirmed")
        self.assertContains(response, "Walk-in customer")

    def test_filters_and_search(self):
        def listed(**params):
            return list(self.client.get(url("list"), params).context["page"].object_list)

        self.assertEqual(listed(status="confirmed"), [self.for_customer])
        self.assertEqual(listed(q="asha"), [self.for_customer])
        self.assertEqual(listed(q="walk-in"), [self.walk_in])
        self.assertEqual(listed(q=self.walk_in.number), [self.walk_in])
        self.assertEqual(listed(mine="1"), [self.for_customer])
        self.assertEqual(len(listed(status="bogus")), 2)

    def test_pagination_keeps_filters(self):
        for _ in range(PER_PAGE + 1):
            make_sale(self.seller)
        response = self.client.get(url("list"), {"status": "draft", "q": "walk"})
        self.assertEqual(len(response.context["page"].object_list), PER_PAGE)
        self.assertContains(response, "?status=draft&amp;q=walk&amp;page=2")
        page2 = self.client.get(url("list"), {"status": "draft", "q": "walk", "page": 2})
        self.assertEqual(len(page2.context["page"].object_list), 2)

    def test_seller_list_title_and_scope(self):
        self.client.force_login(self.seller)
        response = self.client.get(url("list"))
        self.assertContains(response, "My sales orders")
        self.assertNotContains(response, 'name="mine"')
        self.assertEqual(list(response.context["page"].object_list), [self.walk_in])
