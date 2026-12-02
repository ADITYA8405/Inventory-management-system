from django import forms
from django.db.models import Q

from apps.parties.models import Supplier
from apps.products.forms import BootstrapFormMixin
from apps.products.models import Product

from .models import PurchaseOrder, PurchaseOrderItem


class PurchaseOrderForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = PurchaseOrder
        fields = ["supplier", "order_date", "expected_date", "notes"]
        widgets = {
            "order_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "expected_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Active suppliers, plus the current one so an existing draft whose
        # supplier was since deactivated still renders (submission re-checks).
        current = Q(pk=self.instance.supplier_id) if self.instance.supplier_id else Q(pk__in=[])
        self.fields["supplier"].queryset = Supplier.objects.filter(Q(is_active=True) | current)


class ProductChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        label = f"{obj.name} ({obj.sku})"
        return label if obj.is_active else f"{label} (inactive)"


class PurchaseOrderItemForm(BootstrapFormMixin, forms.ModelForm):
    product = ProductChoiceField(queryset=Product.objects.none())
    quantity_ordered = forms.IntegerField(min_value=1, label="Quantity",
                                          widget=forms.NumberInput(attrs={"step": "1"}))

    class Meta:
        model = PurchaseOrderItem
        fields = ["product", "quantity_ordered", "unit_cost"]
        labels = {"unit_cost": "Unit cost (₹)"}
        widgets = {
            "unit_cost": forms.NumberInput(attrs={"min": "0", "step": "0.01",
                                                  "placeholder": "Product cost"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = Q(pk=self.instance.product_id) if self.instance.product_id else Q(pk__in=[])
        self.fields["product"].queryset = Product.objects.filter(Q(is_active=True) | current)
        self.fields["unit_cost"].required = False
        self.fields["unit_cost"].help_text = None

    def clean(self):
        cleaned = super().clean()
        product = cleaned.get("product")
        if product is None:
            return cleaned
        # Snapshot the product's current cost price when the line is added
        # (left blank), or when the product is swapped without a new price.
        # An entered price is kept as the negotiated price.
        swapped = "product" in self.changed_data and "unit_cost" not in self.changed_data
        if cleaned.get("unit_cost") is None or (self.instance.pk and swapped):
            cleaned["unit_cost"] = product.cost_price
        return cleaned


class BaseItemFormSet(forms.BaseInlineFormSet):
    # Django's formset validate_unique() rejects the same product on two rows
    # (ignoring rows marked for removal); the database constraint backs it up.
    def get_unique_error_message(self, unique_check):
        if "product" in unique_check:
            return "Each product can appear only once on a purchase order. Combine the duplicate rows."
        return super().get_unique_error_message(unique_check)


ItemFormSet = forms.inlineformset_factory(
    PurchaseOrder,
    PurchaseOrderItem,
    form=PurchaseOrderItemForm,
    formset=BaseItemFormSet,
    extra=3,
    can_delete=True,
)


class ReceiveForm(forms.Form):
    """One quantity field per line that still has goods outstanding."""

    notes = forms.CharField(
        required=False, label="Receipt notes",
        help_text="Optional, e.g. the supplier's delivery note number.",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, order, **kwargs):
        super().__init__(*args, **kwargs)
        self.items = list(order.items.select_related("product"))
        for item in self.items:
            if item.is_fully_received:
                continue
            self.fields[self.field_name(item)] = forms.IntegerField(
                min_value=0, max_value=item.quantity_remaining, initial=0, required=False,
                label=f"Receive now: {item.product.name}",
                widget=forms.NumberInput(attrs={"class": "form-control text-end", "min": "0",
                                                "max": str(item.quantity_remaining), "step": "1"}),
            )

    @staticmethod
    def field_name(item):
        return f"item_{item.pk}"

    def rows(self):
        """(item, bound field or None) for the template."""
        return [(item, None if item.is_fully_received else self[self.field_name(item)])
                for item in self.items]

    def quantities(self):
        return {item.pk: self.cleaned_data.get(self.field_name(item)) or 0
                for item in self.items if not item.is_fully_received}

    def full_clean(self):
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                widget = self.fields[name].widget
                widget.attrs["class"] = f"{widget.attrs.get('class', '')} is-invalid".strip()

    def clean(self):
        cleaned = super().clean()
        if not self.errors and not any(self.quantities().values()):
            raise forms.ValidationError("Enter a quantity to receive for at least one item.")
        return cleaned
