from django import forms

from apps.products.forms import BootstrapFormMixin

from .models import Customer, Supplier


class PartyFormMixin(BootstrapFormMixin):
    """
    Pass include_status=False to drop the is_active field, e.g. for a Sales
    Employee registering a customer: new records then use the model default
    (active) and the status can't be set from the form.
    """

    def __init__(self, *args, include_status=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not include_status:
            del self.fields["is_active"]


class SupplierForm(PartyFormMixin, forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ["name", "contact_person", "email", "phone", "address", "notes", "is_active"]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }


class CustomerForm(PartyFormMixin, forms.ModelForm):
    class Meta:
        model = Customer
        fields = ["name", "email", "phone", "address", "notes", "is_active"]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }
