from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.inventory.models import StockBalance, StockMovement
from apps.purchasing.models import PurchaseOrder, PurchaseOrderItem
from apps.purchasing.views import PER_PAGE

from .factories import make_order, make_product, make_supplier

S = PurchaseOrder.Status


def url(name, *args):
    return reverse(f"purchasing:purchase_order_{name}", args=args)


def items_data(rows=(), existing=0, total=None):
    """Inline formset POST data. rows: dicts with product/quantity_ordered/unit_cost/id/DELETE."""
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


class PurchasingViewTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.supplier = make_supplier("Acme Supplies")
        cls.other_supplier = make_supplier("Zenith Traders")
        cls.cola = make_product("COLA-1", name="Cola", cost_price=Decimal("12.50"))
        cls.chips = make_product("CHIP-1", name="Chips", cost_price=Decimal("4.00"))

    def order_data(self, supplier=None, **overrides):
        data = {"supplier": (supplier or self.supplier).pk, "order_date": "2026-11-20",
                "expected_date": "", "notes": ""}
        data.update(overrides)
        return data

    def all_paths(self, order):
        return {
            "get": [url("list"), url("create"), url("detail", order.pk), url("edit", order.pk),
                    url("receive", order.pk)],
            "post": [url("create"), url("edit", order.pk), url("submit", order.pk),
                     url("receive", order.pk)],
        }


class AccessTests(PurchasingViewTestCase):
    def setUp(self):
        self.draft = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)])
        self.submitted = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)],
                                    submit=True)

    def test_anonymous_redirected_to_login(self):
        paths = self.all_paths(self.draft)
        for method in ("get", "post"):
            for path in paths[method]:
                with self.subTest(method=method, path=path):
                    response = getattr(self.client, method)(path)
                    self.assertEqual(response.status_code, 302)
                    self.assertTrue(response.url.startswith(f"/accounts/login/?next={path}"))

    def test_sales_employee_and_no_role_get_403_everywhere(self):
        for user in (self.seller, self.no_role):
            self.client.force_login(user)
            for order in (self.draft, self.submitted):
                paths = self.all_paths(order)
                for method in ("get", "post"):
                    for path in paths[method]:
                        with self.subTest(user=user.username, method=method, path=path):
                            response = getattr(self.client, method)(path, {"q": "1"})
                            self.assertEqual(response.status_code, 403)
        self.draft.refresh_from_db()
        self.submitted.refresh_from_db()
        self.assertEqual((self.draft.status, self.submitted.status), (S.DRAFT, S.SUBMITTED))
        self.assertFalse(StockMovement.objects.exists())
        self.assertEqual(PurchaseOrder.objects.count(), 2)

    def test_sales_employee_sees_no_purchasing_links_or_costs(self):
        self.client.force_login(self.seller)
        for path in ("/", reverse("products:product_list"), reverse("parties:customer_list")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertNotContains(response, url("list"))
                self.assertNotContains(response, "12.50")

    def test_administrator_sees_purchasing_link(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/"), url("list"))
        self.assertContains(self.client.get(url("list")), url("list"))

    def test_missing_order_is_404(self):
        self.client.force_login(self.admin)
        for name in ("detail", "edit", "receive"):
            with self.subTest(view=name):
                self.assertEqual(self.client.get(url(name, 999999)).status_code, 404)
        self.assertEqual(self.client.post(url("submit", 999999)).status_code, 404)

    def test_submit_is_post_only(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url("submit", self.draft.pk)).status_code, 405)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, S.DRAFT)

    def test_state_changes_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(url("submit", self.draft.pk)).status_code, 403)
        line = self.submitted.items.get()
        self.assertEqual(client.post(url("receive", self.submitted.pk),
                                     {f"item_{line.pk}": "5"}).status_code, 403)
        self.assertFalse(StockMovement.objects.exists())


class ListTests(PurchasingViewTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        self.draft = make_order(self.admin, supplier=self.supplier,
                                lines=[(self.cola, 2, "12.50"), (self.chips, 3, "0.10")])
        self.submitted = make_order(self.admin, supplier=self.other_supplier,
                                    lines=[(self.cola, 1)], submit=True)

    def test_list_shows_totals_in_inr_and_status(self):
        response = self.client.get(url("list"))
        self.assertContains(response, self.draft.number)
        self.assertContains(response, "₹25.30")
        self.assertContains(response, "Draft")
        self.assertContains(response, "Submitted")
        orders = {o.pk: o for o in response.context["page"].object_list}
        self.assertEqual(orders[self.draft.pk].order_total, Decimal("25.30"))
        self.assertEqual(orders[self.draft.pk].item_count, 2)

    def test_status_filter(self):
        response = self.client.get(url("list"), {"status": "submitted"})
        self.assertEqual(list(response.context["page"].object_list), [self.submitted])
        response = self.client.get(url("list"), {"status": "bogus"})
        self.assertEqual(response.context["status"], "")
        self.assertEqual(response.context["page"].paginator.count, 2)

    def test_search_by_supplier_and_number(self):
        response = self.client.get(url("list"), {"q": "zenith"})
        self.assertEqual(list(response.context["page"].object_list), [self.submitted])
        response = self.client.get(url("list"), {"q": self.draft.number.lower()})
        self.assertEqual(list(response.context["page"].object_list), [self.draft])

    def test_pagination_keeps_filters(self):
        for _ in range(PER_PAGE + 2):
            make_order(self.admin, supplier=self.supplier)
        response = self.client.get(url("list"), {"status": "draft", "q": "acme"})
        self.assertEqual(len(response.context["page"].object_list), PER_PAGE)
        self.assertContains(response, "?status=draft&amp;q=acme&amp;page=2")
        page2 = self.client.get(url("list"), {"status": "draft", "q": "acme", "page": 2})
        self.assertEqual(len(page2.context["page"].object_list), 3)


class DraftFormTests(PurchasingViewTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_create_with_items_snapshots_cost_and_keeps_override(self):
        data = self.order_data(notes="First order")
        data.update(items_data([
            {"product": self.cola.pk, "quantity_ordered": "10", "unit_cost": ""},
            {"product": self.chips.pk, "quantity_ordered": "5", "unit_cost": "3.75"},
        ], total=3))
        response = self.client.post(url("create"), data)
        order = PurchaseOrder.objects.get()
        self.assertRedirects(response, url("detail", order.pk))
        self.assertEqual(order.status, S.DRAFT)
        self.assertEqual(order.created_by, self.admin)
        costs = dict(order.items.values_list("product__sku", "unit_cost"))
        self.assertEqual(costs, {"COLA-1": Decimal("12.50"), "CHIP-1": Decimal("3.75")})
        self.assertFalse(StockMovement.objects.exists())
        detail = self.client.get(url("detail", order.pk))
        self.assertContains(detail, "₹143.75")  # 125.00 + 18.75

    def test_create_without_items_allowed_as_draft(self):
        response = self.client.post(url("create"), {**self.order_data(), **items_data(total=3)})
        order = PurchaseOrder.objects.get()
        self.assertRedirects(response, url("detail", order.pk))
        self.assertEqual(order.items.count(), 0)

    def test_create_rejects_inactive_supplier_and_product(self):
        gone_supplier = make_supplier("Gone", is_active=False)
        gone_product = make_product("GONE-1", is_active=False)
        data = self.order_data(supplier=gone_supplier)
        data.update(items_data([{"product": gone_product.pk, "quantity_ordered": "1"}]))
        response = self.client.post(url("create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("supplier", response.context["form"].errors)
        self.assertIn("product", response.context["formset"].forms[0].errors)
        self.assertContains(response, "is-invalid")
        self.assertFalse(PurchaseOrder.objects.exists())

    def test_create_rejects_duplicate_products_and_bad_quantities(self):
        data = self.order_data()
        data.update(items_data([
            {"product": self.cola.pk, "quantity_ordered": "1"},
            {"product": self.cola.pk, "quantity_ordered": "2"},
        ]))
        response = self.client.post(url("create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Each product can appear only once on a purchase order.")
        data = self.order_data()
        data.update(items_data([{"product": self.cola.pk, "quantity_ordered": "0",
                                 "unit_cost": "-1"}]))
        response = self.client.post(url("create"), data)
        errors = response.context["formset"].forms[0].errors
        self.assertIn("quantity_ordered", errors)
        self.assertIn("unit_cost", errors)
        self.assertFalse(PurchaseOrder.objects.exists())

    def test_edit_draft_add_change_and_remove_items(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5, "11.00")])
        line = order.items.get()
        data = self.order_data(supplier=self.other_supplier, expected_date="2026-12-01")
        data.update(items_data([
            {"id": line.pk, "product": self.cola.pk, "quantity_ordered": "8", "unit_cost": "11.00",
             "DELETE": None},
            {"product": self.chips.pk, "quantity_ordered": "2", "unit_cost": ""},
        ], existing=1, total=4))
        response = self.client.post(url("edit", order.pk), data)
        self.assertRedirects(response, url("detail", order.pk))
        order.refresh_from_db()
        self.assertEqual(order.supplier, self.other_supplier)
        self.assertEqual(dict(order.items.values_list("product__sku", "quantity_ordered")),
                         {"COLA-1": 8, "CHIP-1": 2})
        line.refresh_from_db()
        self.assertEqual(line.unit_cost, Decimal("11.00"))  # negotiated price kept

        data = self.order_data(supplier=self.other_supplier)
        lines = list(order.items.order_by("pk"))
        data.update(items_data([
            {"id": lines[0].pk, "product": self.cola.pk, "quantity_ordered": "8",
             "unit_cost": "11.00", "DELETE": "on"},
            {"id": lines[1].pk, "product": self.chips.pk, "quantity_ordered": "2",
             "unit_cost": "4.00"},
        ], existing=2, total=2))
        self.client.post(url("edit", order.pk), data)
        self.assertEqual(list(order.items.values_list("product__sku", flat=True)), ["CHIP-1"])

    def test_existing_draft_line_keeps_snapshot_when_product_cost_changes(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)])
        line = order.items.get()
        self.cola.cost_price = Decimal("99.00")
        self.cola.save()
        data = self.order_data()
        data.update(items_data([{"id": line.pk, "product": self.cola.pk, "quantity_ordered": "6",
                                 "unit_cost": "12.50"}], existing=1))
        self.client.post(url("edit", order.pk), data)
        line.refresh_from_db()
        self.assertEqual((line.quantity_ordered, line.unit_cost), (6, Decimal("12.50")))

    def test_submitted_order_cannot_be_edited(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)], submit=True)
        line = order.items.get()
        self.assertRedirects(self.client.get(url("edit", order.pk)), url("detail", order.pk))
        data = self.order_data(supplier=self.other_supplier)
        data.update(items_data([{"id": line.pk, "product": self.chips.pk, "quantity_ordered": "50",
                                 "unit_cost": "0.01"}], existing=1))
        response = self.client.post(url("edit", order.pk), data, follow=True)
        self.assertContains(response, "can no longer be edited")
        order.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(order.supplier, self.supplier)
        self.assertEqual((line.product, line.quantity_ordered, line.unit_cost),
                         (self.cola, 5, Decimal("12.50")))
        self.assertNotContains(self.client.get(url("detail", order.pk)), url("edit", order.pk))

    def test_submit_via_post(self):
        order = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 5)])
        response = self.client.post(url("submit", order.pk), follow=True)
        self.assertRedirects(response, url("detail", order.pk))
        self.assertContains(response, "submitted to the supplier")
        order.refresh_from_db()
        self.assertEqual(order.status, S.SUBMITTED)
        self.assertFalse(StockBalance.objects.exists())

    def test_submit_empty_draft_shows_error(self):
        order = make_order(self.admin, supplier=self.supplier)
        response = self.client.post(url("submit", order.pk), follow=True)
        self.assertContains(response, "Add at least one item before submitting.")
        order.refresh_from_db()
        self.assertEqual(order.status, S.DRAFT)


class ReceiveViewTests(PurchasingViewTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        self.order = make_order(self.admin, supplier=self.supplier,
                                lines=[(self.cola, 10), (self.chips, 4)], submit=True)
        self.cola_line = self.order.items.get(product=self.cola)
        self.chips_line = self.order.items.get(product=self.chips)

    def post(self, cola="", chips="", **extra):
        data = {f"item_{self.cola_line.pk}": cola, f"item_{self.chips_line.pk}": chips, **extra}
        return self.client.post(url("receive", self.order.pk), data)

    def test_receive_page_shows_quantities(self):
        response = self.client.get(url("receive", self.order.pk))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Previously received")
        self.assertContains(response, f'name="item_{self.cola_line.pk}"')

    def test_partial_then_complete_receipt(self):
        response = self.post(cola="4", chips="0", notes="DN-77")
        self.assertRedirects(response, url("detail", self.order.pk))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, S.PARTIALLY_RECEIVED)
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 4)
        movement = StockMovement.objects.get()
        self.assertEqual((movement.quantity, movement.notes, movement.purchase_order_item),
                         (4, "DN-77", self.cola_line))

        page = self.client.get(url("receive", self.order.pk))
        self.assertContains(page, "<td class=\"text-end\">6</td>", html=False)  # remaining
        response = self.post(cola="6", chips="4")
        self.assertRedirects(response, url("detail", self.order.pk))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, S.RECEIVED)
        self.assertEqual(StockMovement.objects.count(), 3)
        detail = self.client.get(url("detail", self.order.pk))
        self.assertContains(detail, "Receiving history")
        self.assertNotContains(detail, url("receive", self.order.pk))

    def test_fully_received_line_has_no_input(self):
        self.post(chips="4")
        response = self.client.get(url("receive", self.order.pk))
        self.assertNotContains(response, f'name="item_{self.chips_line.pk}"')
        self.assertContains(response, "Complete")
        # Posting a value for the completed line is ignored, not applied.
        self.post(cola="1", chips="3")
        self.chips_line.refresh_from_db()
        self.assertEqual(self.chips_line.quantity_received, 4)

    def test_over_receiving_rejected_with_field_error(self):
        response = self.post(cola="11")
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"item_{self.cola_line.pk}", response.context["form"].errors)
        self.assertContains(response, "is-invalid")
        self.assertFalse(StockMovement.objects.exists())

    def test_zero_and_negative_rejected(self):
        for cola, chips in (("0", "0"), ("", ""), ("-1", "0")):
            with self.subTest(cola=cola, chips=chips):
                response = self.post(cola=cola, chips=chips)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors)
        self.assertContains(self.post(), "Enter a quantity to receive for at least one item.")
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())

    def test_draft_and_received_orders_cannot_be_received(self):
        draft = make_order(self.admin, supplier=self.supplier, lines=[(self.cola, 1)])
        line = draft.items.get()
        for method in ("get", "post"):
            response = getattr(self.client, method)(url("receive", draft.pk),
                                                    {f"item_{line.pk}": "1"}, follow=True)
            self.assertContains(response, "be received against a draft purchase order")
        self.post(cola="10", chips="4")
        response = self.client.post(url("receive", self.order.pk),
                                    {f"item_{self.cola_line.pk}": "1"}, follow=True)
        self.assertContains(response, "be received against a received purchase order")
        self.assertEqual(StockBalance.objects.get(product=self.cola).quantity, 10)

    def test_stale_form_rechecked_under_lock(self):
        # Simulate another receipt landing between page load and submit:
        # the form allows 10 but the service, re-reading under lock, allows 4.
        PurchaseOrderItem.objects.filter(pk=self.cola_line.pk).update(quantity_received=6)
        from apps.purchasing import forms as purchasing_forms

        original_init = purchasing_forms.ReceiveForm.__init__

        def stale_init(form, *args, order, **kwargs):
            original_init(form, *args, order=order, **kwargs)
            for item in form.items:
                if item.pk == self.cola_line.pk:
                    form.fields[form.field_name(item)].max_value = 10
                    form.fields[form.field_name(item)].validators = []

        from unittest import mock
        with mock.patch.object(purchasing_forms.ReceiveForm, "__init__", stale_init):
            response = self.post(cola="10")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "only 4 remaining")
        self.assertFalse(StockMovement.objects.exists())
