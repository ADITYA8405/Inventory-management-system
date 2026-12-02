from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from apps.parties.models import Customer, Supplier

MODELS = (Supplier, Customer)


class PartyModelTests(TestCase):
    def test_name_is_required(self):
        for model in MODELS:
            for name in ("", "   "):
                with self.subTest(model=model.__name__, name=name):
                    with self.assertRaises(ValidationError) as ctx:
                        model(name=name).full_clean()
                    self.assertIn("name", ctx.exception.message_dict)

    def test_empty_name_rejected_by_database(self):
        for model in MODELS:
            with self.subTest(model=model.__name__):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    model.objects.create(name="   ")  # stripped on save

    def test_contact_details_are_optional(self):
        for model in MODELS:
            with self.subTest(model=model.__name__):
                record = model(name="Acme")
                record.full_clean()
                record.save()
                for field in ("email", "phone", "address", "notes"):
                    self.assertEqual(getattr(record, field), "")
        Supplier(name="Acme", contact_person="").full_clean()

    def test_email_validated(self):
        for model in MODELS:
            with self.subTest(model=model.__name__):
                with self.assertRaises(ValidationError) as ctx:
                    model(name="Acme", email="not-an-email").full_clean()
                self.assertIn("email", ctx.exception.message_dict)
                model(name="Acme", email="orders@example.com").full_clean()

    def test_whitespace_is_stripped(self):
        supplier = Supplier(name="  Acme  ", contact_person=" Ravi ", email=" a@example.com ",
                            phone=" 98765 43210 ", address="  Pune\n", notes=" n ")
        supplier.full_clean()
        supplier.save()
        supplier.refresh_from_db()
        self.assertEqual(
            (supplier.name, supplier.contact_person, supplier.email, supplier.phone,
             supplier.address, supplier.notes),
            ("Acme", "Ravi", "a@example.com", "98765 43210", "Pune", "n"),
        )
        customer = Customer.objects.create(name="  Asha ", phone=" 1 ")
        self.assertEqual((customer.name, customer.phone), ("Asha", "1"))

    def test_duplicate_names_and_shared_contacts_allowed(self):
        for model in MODELS:
            with self.subTest(model=model.__name__):
                for _ in range(2):
                    record = model(name="Sharma Traders", email="info@example.com", phone="12345")
                    record.full_clean()
                    record.save()
                self.assertEqual(model.objects.filter(name="Sharma Traders").count(), 2)

    def test_active_default_and_timestamps(self):
        for model in MODELS:
            with self.subTest(model=model.__name__):
                record = model.objects.create(name="Acme")
                self.assertTrue(record.is_active)
                self.assertIsNotNone(record.created_at)
                self.assertIsNotNone(record.updated_at)
                created, updated = record.created_at, record.updated_at
                record.notes = "changed"
                record.save()
                self.assertEqual(record.created_at, created)
                self.assertGreater(record.updated_at, updated)

    def test_ordering_by_name_and_active_queryset(self):
        for model in MODELS:
            with self.subTest(model=model.__name__):
                b = model.objects.create(name="Beta")
                a = model.objects.create(name="Alpha")
                gone = model.objects.create(name="Gamma", is_active=False)
                self.assertEqual(list(model.objects.all()), [a, b, gone])
                # Future purchase/sale forms must offer only these.
                self.assertEqual(list(model.objects.active()), [a, b])

    def test_str(self):
        self.assertEqual(str(Supplier(name="Acme")), "Acme")
        self.assertEqual(str(Customer(name="Asha")), "Asha")
