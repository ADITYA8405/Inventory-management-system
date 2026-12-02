from django import forms
from django.db.models import Q

from .models import Category, Product


class BootstrapFormMixin:
    """Add Bootstrap 5 classes to every widget, plus is-invalid on errors."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                css = "form-check-input"
            elif isinstance(widget, forms.Select):
                css = "form-select"
            else:
                css = "form-control"
            widget.attrs["class"] = f"{widget.attrs.get('class', '')} {css}".strip()

    def full_clean(self):
        """Mark fields that failed validation with Bootstrap's is-invalid."""
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                widget = self.fields[name].widget
                classes = widget.attrs.get("class", "").split()
                if "is-invalid" not in classes:
                    widget.attrs["class"] = " ".join([*classes, "is-invalid"])


class CategoryForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "description", "is_active"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class CategoryChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.name if obj.is_active else f"{obj.name} (inactive)"


class ProductForm(BootstrapFormMixin, forms.ModelForm):
    category = CategoryChoiceField(queryset=Category.objects.none())

    class Meta:
        model = Product
        fields = [
            "name",
            "sku",
            "category",
            "description",
            "cost_price",
            "selling_price",
            "low_stock_threshold",
            "is_active",
        ]
        labels = {"cost_price": "Cost price (₹)", "selling_price": "Selling price (₹)"}
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "cost_price": forms.NumberInput(attrs={"min": "0", "step": "0.01"}),
            "selling_price": forms.NumberInput(attrs={"min": "0", "step": "0.01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Offer active categories, plus the product's current one so an
        # existing product in a since-deactivated category stays editable.
        # The model's clean() enforces the same rule server-side.
        current = Q(pk=self.instance.category_id) if self.instance.category_id else Q(pk__in=[])
        self.fields["category"].queryset = Category.objects.filter(Q(is_active=True) | current)
