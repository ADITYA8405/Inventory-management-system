from django.contrib.auth.models import Group
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.constants import ADMINISTRATOR, SALES_EMPLOYEE
from apps.accounts.tests.helpers import make_user
from apps.parties.models import Customer, Supplier
from apps.parties.views import PER_PAGE


def url(name, *args):
    return reverse(f"parties:{name}", args=args)


class PartiesTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("admin1", role=ADMINISTRATOR)
        cls.seller = make_user("seller1", role=SALES_EMPLOYEE)
        cls.no_role = make_user("norole")
        cls.acme = Supplier.objects.create(name="Acme Supplies", contact_person="Ravi Kumar",
                                           email="sales@acme.example", phone="020-5550101")
        cls.old_supplier = Supplier.objects.create(name="Bygone Ltd", is_active=False)
        cls.asha = Customer.objects.create(name="Asha Patel", email="asha@example.com",
                                           phone="98200 00001")
        cls.lapsed = Customer.objects.create(name="Lapsed Customer", is_active=False)

    def supplier_paths(self):
        pk = self.acme.pk
        return {
            "get": [url("supplier_list"), url("supplier_detail", pk), url("supplier_create"),
                    url("supplier_edit", pk)],
            "post": [url("supplier_create"), url("supplier_edit", pk),
                     url("supplier_deactivate", pk)],
        }


class AnonymousAccessTests(PartiesTestCase):
    def test_every_page_redirects_to_login(self):
        for kind, pk in (("supplier", self.acme.pk), ("customer", self.asha.pk)):
            for path in (url(f"{kind}_list"), url(f"{kind}_detail", pk), url(f"{kind}_create"),
                         url(f"{kind}_edit", pk)):
                with self.subTest(path=path):
                    self.assertRedirects(self.client.get(path), f"/accounts/login/?next={path}",
                                         fetch_redirect_response=False)

    def test_posts_redirect_to_login_without_change(self):
        for path in (url("supplier_deactivate", self.acme.pk),
                     url("customer_deactivate", self.asha.pk), url("customer_create")):
            with self.subTest(path=path):
                response = self.client.post(path, {"name": "Intruder"})
                self.assertTrue(response.url.startswith("/accounts/login/"))
        self.acme.refresh_from_db()
        self.asha.refresh_from_db()
        self.assertTrue(self.acme.is_active and self.asha.is_active)
        self.assertFalse(Customer.objects.filter(name="Intruder").exists())


class SalesEmployeeTests(PartiesTestCase):
    def setUp(self):
        self.client.force_login(self.seller)

    def test_cannot_access_suppliers_by_direct_url(self):
        paths = self.supplier_paths()
        for path in paths["get"]:
            with self.subTest(method="GET", path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        for path in paths["post"]:
            with self.subTest(method="POST", path=path):
                self.assertEqual(self.client.post(path, {"name": "Hacked"}).status_code, 403)
        self.acme.refresh_from_db()
        self.assertEqual(self.acme.name, "Acme Supplies")
        self.assertTrue(self.acme.is_active)
        self.assertFalse(Supplier.objects.filter(name="Hacked").exists())

    def test_sees_only_active_customers(self):
        response = self.client.get(url("customer_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["page"].object_list), [self.asha])
        self.assertNotContains(response, "Lapsed Customer")

    def test_status_filter_cannot_reveal_inactive_customers(self):
        response = self.client.get(url("customer_list"), {"status": "inactive"})
        self.assertNotContains(response, "Lapsed Customer")
        self.assertNotContains(response, 'name="status"')

    def test_customer_detail_active_only(self):
        self.assertContains(self.client.get(url("customer_detail", self.asha.pk)), "Asha Patel")
        self.assertEqual(self.client.get(url("customer_detail", self.lapsed.pk)).status_code, 404)

    def test_can_create_customer_always_active(self):
        form_page = self.client.get(url("customer_create"))
        self.assertEqual(form_page.status_code, 200)
        self.assertNotIn("is_active", form_page.context["form"].fields)
        # A tampered is_active value is ignored: the field isn't on the form.
        response = self.client.post(url("customer_create"),
                                    {"name": " Walk-in Wholesale ", "phone": "1", "is_active": ""})
        customer = Customer.objects.get(name="Walk-in Wholesale")
        self.assertRedirects(response, url("customer_detail", customer.pk))
        self.assertTrue(customer.is_active)

    def test_cannot_edit_or_deactivate_customers(self):
        for path in (url("customer_edit", self.asha.pk), url("customer_deactivate", self.asha.pk)):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
                self.assertEqual(self.client.post(path, {"name": "Changed"}).status_code, 403)
        self.asha.refresh_from_db()
        self.assertEqual(self.asha.name, "Asha Patel")
        self.assertTrue(self.asha.is_active)

    def test_management_controls_hidden(self):
        response = self.client.get(url("customer_detail", self.asha.pk))
        self.assertNotContains(response, url("customer_edit", self.asha.pk))
        self.assertNotContains(response, url("customer_deactivate", self.asha.pk))
        self.assertContains(self.client.get(url("customer_list")), url("customer_create"))

    def test_supplier_navigation_hidden(self):
        for path in ("/", url("customer_list"), reverse("products:product_list")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertNotContains(response, url("supplier_list"))
                self.assertContains(response, url("customer_list"))

    def test_cannot_reach_parties_admin(self):
        for path in ("/admin/parties/customer/", "/admin/parties/supplier/",
                     "/admin/parties/customer/add/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/admin/login/", response.url)


class NoRoleTests(PartiesTestCase):
    def test_user_without_role_is_forbidden(self):
        self.client.force_login(self.no_role)
        for path in (url("supplier_list"), url("customer_list"), url("customer_create")):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        home = self.client.get("/")
        self.assertNotContains(home, url("customer_list"))
        self.assertNotContains(home, url("supplier_list"))


class AdministratorTests(PartiesTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_navigation_shows_both(self):
        for path in ("/", url("customer_list")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertContains(response, url("supplier_list"))
                self.assertContains(response, url("customer_list"))

    def test_sees_active_and_inactive_records(self):
        self.assertEqual(set(self.client.get(url("supplier_list")).context["page"].object_list),
                         {self.acme, self.old_supplier})
        self.assertEqual(set(self.client.get(url("customer_list")).context["page"].object_list),
                         {self.asha, self.lapsed})
        self.assertContains(self.client.get(url("customer_detail", self.lapsed.pk)), "Inactive")
        self.assertContains(self.client.get(url("supplier_detail", self.old_supplier.pk)), "Inactive")

    def test_supplier_crud(self):
        response = self.client.post(url("supplier_create"), {
            "name": "  Nova Traders ", "contact_person": "Meera", "email": "nova@example.com",
            "phone": "", "address": "", "notes": "", "is_active": "on",
        })
        supplier = Supplier.objects.get(name="Nova Traders")
        self.assertRedirects(response, url("supplier_detail", supplier.pk))
        self.assertContains(self.client.get(url("supplier_detail", supplier.pk)), "Meera")

        response = self.client.post(url("supplier_edit", supplier.pk), {
            "name": "Nova Traders Pvt", "contact_person": "", "email": "", "is_active": "on",
        })
        self.assertRedirects(response, url("supplier_detail", supplier.pk))
        supplier.refresh_from_db()
        self.assertEqual((supplier.name, supplier.contact_person), ("Nova Traders Pvt", ""))

    def test_customer_crud(self):
        response = self.client.post(url("customer_create"), {"name": "Ravi", "is_active": "on"})
        customer = Customer.objects.get(name="Ravi")
        self.assertRedirects(response, url("customer_detail", customer.pk))
        self.client.post(url("customer_edit", customer.pk), {"name": "Ravi S", "is_active": "on"})
        customer.refresh_from_db()
        self.assertEqual(customer.name, "Ravi S")

    def test_form_validation_errors(self):
        for name in ("supplier_create", "customer_create"):
            with self.subTest(view=name):
                response = self.client.post(url(name), {"name": "  ", "email": "nope"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(set(response.context["form"].errors), {"name", "email"})
                self.assertContains(response, "is-invalid")

    def test_duplicate_names_allowed_via_form(self):
        self.client.post(url("customer_create"), {"name": "Asha Patel", "is_active": "on"})
        self.assertEqual(Customer.objects.filter(name="Asha Patel").count(), 2)

    def test_deactivate_via_post(self):
        for kind, record in (("supplier", self.acme), ("customer", self.asha)):
            with self.subTest(kind=kind):
                detail = self.client.get(url(f"{kind}_detail", record.pk))
                self.assertContains(detail, f'action="{url(f"{kind}_deactivate", record.pk)}"')
                self.assertContains(detail, "data-confirm=")
                response = self.client.post(url(f"{kind}_deactivate", record.pk))
                self.assertRedirects(response, url(f"{kind}_detail", record.pk))
                record.refresh_from_db()
                self.assertFalse(record.is_active)
                self.assertTrue(type(record).objects.filter(pk=record.pk).exists())  # not deleted

    def test_deactivate_rejects_get(self):
        for kind, record in (("supplier", self.acme), ("customer", self.asha)):
            with self.subTest(kind=kind):
                self.assertEqual(self.client.get(url(f"{kind}_deactivate", record.pk)).status_code, 405)
                record.refresh_from_db()
                self.assertTrue(record.is_active)

    def test_deactivate_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(url("customer_deactivate", self.asha.pk)).status_code, 403)
        self.asha.refresh_from_db()
        self.assertTrue(self.asha.is_active)

    def test_reactivate_via_edit(self):
        self.client.post(url("customer_edit", self.lapsed.pk), {"name": "Lapsed Customer", "is_active": "on"})
        self.lapsed.refresh_from_db()
        self.assertTrue(self.lapsed.is_active)

    def test_missing_records_are_404(self):
        for kind in ("supplier", "customer"):
            for name in ("detail", "edit"):
                with self.subTest(kind=kind, view=name):
                    self.assertEqual(self.client.get(url(f"{kind}_{name}", 999999)).status_code, 404)
            self.assertEqual(self.client.post(url(f"{kind}_deactivate", 999999)).status_code, 404)


class SearchFilterPaginationTests(PartiesTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def names(self, response):
        return [r.name for r in response.context["page"].object_list]

    def test_supplier_search_name_contact_email_phone(self):
        for query in ("acme", "ravi", "SALES@ACME", "5550101"):
            with self.subTest(q=query):
                response = self.client.get(url("supplier_list"), {"q": query})
                self.assertEqual(self.names(response), ["Acme Supplies"])

    def test_customer_search_name_email_phone(self):
        for query in ("patel", "asha@", "98200"):
            with self.subTest(q=query):
                self.assertEqual(self.names(self.client.get(url("customer_list"), {"q": query})),
                                 ["Asha Patel"])
        self.assertContains(self.client.get(url("customer_list"), {"q": "zzz"}), "No customers found.")

    def test_status_filter(self):
        self.assertEqual(self.names(self.client.get(url("customer_list"), {"status": "inactive"})),
                         ["Lapsed Customer"])
        self.assertEqual(self.names(self.client.get(url("supplier_list"), {"status": "active"})),
                         ["Acme Supplies"])

    def test_pagination_keeps_search_and_filter(self):
        Customer.objects.bulk_create(
            [Customer(name=f"Bulk {i:03}") for i in range(PER_PAGE + 5)]
        )
        response = self.client.get(url("customer_list"), {"q": "bulk", "status": "active"})
        self.assertEqual(len(response.context["page"].object_list), PER_PAGE)
        self.assertEqual(response.context["page"].paginator.count, PER_PAGE + 5)
        self.assertContains(response, "?q=bulk&amp;status=active&amp;page=2")
        page2 = self.client.get(url("customer_list"), {"q": "bulk", "status": "active", "page": 2})
        self.assertEqual(len(page2.context["page"].object_list), 5)
        self.assertEqual(page2.context["page"].object_list[0].name, f"Bulk {PER_PAGE:03}")

    def test_out_of_range_page_shows_last_page(self):
        response = self.client.get(url("customer_list"), {"page": "999"})
        self.assertEqual(response.status_code, 200)


class PermissionGrantTests(TestCase):
    def perms(self, role):
        return set(Group.objects.get(name=role).permissions.filter(
            content_type__app_label="parties").values_list("codename", flat=True))

    def test_role_permissions(self):
        self.assertEqual(self.perms(ADMINISTRATOR), {
            "view_supplier", "add_supplier", "change_supplier",
            "view_customer", "add_customer", "change_customer",
        })
        self.assertEqual(self.perms(SALES_EMPLOYEE), {"view_customer", "add_customer"})

    def test_no_delete_permissions(self):
        for role in (ADMINISTRATOR, SALES_EMPLOYEE):
            with self.subTest(role=role):
                self.assertFalse({p for p in self.perms(role) if p.startswith("delete_")})
