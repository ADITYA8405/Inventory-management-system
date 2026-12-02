from django.test import TestCase

from apps.accounts.constants import ADMINISTRATOR
from apps.accounts.tests.helpers import make_user
from apps.parties.models import Customer, Supplier

ADMIN_URLS = {Supplier: "/admin/parties/supplier/", Customer: "/admin/parties/customer/"}


class PartiesAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user("admin1", role=ADMINISTRATOR))
        self.supplier = Supplier.objects.create(name="Acme")
        self.customer = Customer.objects.create(name="Asha")
        self.records = {Supplier: self.supplier, Customer: self.customer}

    def test_administrator_can_list_search_filter_add_and_change(self):
        for model, base in ADMIN_URLS.items():
            record = self.records[model]
            for path in (base, f"{base}?q=a", f"{base}?is_active__exact=0", f"{base}add/",
                         f"{base}{record.pk}/change/"):
                with self.subTest(path=path):
                    self.assertEqual(self.client.get(path).status_code, 200)

    def test_add_via_admin(self):
        response = self.client.post(f"{ADMIN_URLS[Customer]}add/",
                                    {"name": " Ravi ", "email": "", "phone": "", "address": "",
                                     "notes": "", "is_active": "on"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Customer.objects.filter(name="Ravi").exists())

    def test_no_delete_view_or_action(self):
        for model, base in ADMIN_URLS.items():
            with self.subTest(model=model.__name__):
                record = self.records[model]
                self.assertEqual(self.client.get(f"{base}{record.pk}/delete/").status_code, 403)
                self.assertNotContains(self.client.get(base), "delete_selected")
                response = self.client.post(base, {"action": "delete_selected",
                                                   "_selected_action": [record.pk], "post": "yes"})
                self.assertTrue(model.objects.filter(pk=record.pk).exists())
                self.assertNotEqual(response.status_code, 500)

    def test_bulk_deactivate_and_activate(self):
        for model, base in ADMIN_URLS.items():
            with self.subTest(model=model.__name__):
                record = self.records[model]
                before = record.updated_at
                self.client.post(base, {"action": "deactivate", "_selected_action": [record.pk]})
                record.refresh_from_db()
                self.assertFalse(record.is_active)
                self.assertGreater(record.updated_at, before)
                self.client.post(base, {"action": "activate", "_selected_action": [record.pk]})
                record.refresh_from_db()
                self.assertTrue(record.is_active)

    def test_bulk_actions_require_change_permission(self):
        # A staff user who can only view customers must not be offered or run the actions.
        from django.contrib.auth.models import Permission

        viewer = make_user("viewer")
        viewer.is_staff = True
        viewer.save()
        viewer.user_permissions.add(Permission.objects.get(codename="view_customer"))
        self.client.force_login(viewer)
        base = ADMIN_URLS[Customer]
        self.assertNotContains(self.client.get(base), 'value="deactivate"')
        self.client.post(base, {"action": "deactivate", "_selected_action": [self.customer.pk]})
        self.customer.refresh_from_db()
        self.assertTrue(self.customer.is_active)
