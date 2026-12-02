from django import forms
from django.db.models import Q
from django.utils import timezone

from apps.inventory.services import with_stock_quantity
from apps.parties.models import Customer
from apps.products.forms import BootstrapFormMixin
from apps.products.models import Product
from apps.products.templatetags.money import format_inr

from .models import VIEW_ALL_PERMISSION, SalesOrder, SalesOrderItem

WALK_IN_LABEL = "Walk-in customer"


# Who may choose an order date other than the one the server sets. The same
# Administrator-only permission that lets a user manage every employee's
# orders; Sales Employees don't have it.
CHOOSE_ORDER_DATE_PERMISSION = VIEW_ALL_PERMISSION


class SalesOrderForm(BootstrapFormMixin, forms.ModelForm):
    """
    Order dates: Sales Employees can't choose one. The field is disabled, so
    Django ignores any submitted value and keeps the order's date (today, in
    the configured time zone, for a new order). Administrators may record an
    earlier date (e.g. a sale taken offline) but never a future one.
    Performance reports use confirmed_at, which the server sets on
    confirmation, so order_date can't move a sale between reporting periods.
    """

    class Meta:
        model = SalesOrder
        fields = ["customer", "order_date", "notes"]
        widgets = {
            "order_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.can_choose_date = user.has_perm(CHOOSE_ORDER_DATE_PERMISSION)
        if not self.can_choose_date:
            date_field = self.fields["order_date"]
            date_field.disabled = True
            date_field.help_text = "Set automatically to the day the order is created."
        field = self.fields["customer"]
        # Active customers, plus the current one so a draft whose customer was
        # since deactivated still renders (validation and confirmation refuse it).
        current = Q(pk=self.instance.customer_id) if self.instance.customer_id else Q(pk__in=[])
        field.queryset = Customer.objects.filter(Q(is_active=True) | current)
        field.empty_label = WALK_IN_LABEL
        field.help_text = "Choose “Walk-in customer” for a sale without a customer record."

    def clean_order_date(self):
        order_date = self.cleaned_data.get("order_date")
        if order_date and self.can_choose_date and order_date > timezone.localdate():
            raise forms.ValidationError("The order date can't be in the future.", code="future_date")
        return order_date


class SaleProductSelect(forms.Select):
    """Adds data-price / data-stock to each option for the live totals script."""

    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        product = getattr(value, "instance", None)
        if product is not None:
            option["attrs"]["data-price"] = f"{product.selling_price:.2f}"
            option["attrs"]["data-stock"] = str(product.stock_quantity)
        return option


class SaleProductChoiceField(forms.ModelChoiceField):
    """Shows the selling price and current stock; never the cost price."""

    widget = SaleProductSelect

    def label_from_instance(self, obj):
        label = f"{obj.name} ({obj.sku}) · {format_inr(obj.selling_price)} · {obj.stock_quantity} in stock"
        return label if obj.is_active else f"{label} (inactive)"


class SalesOrderItemForm(BootstrapFormMixin, forms.ModelForm):
    product = SaleProductChoiceField(queryset=Product.objects.none())
    quantity = forms.IntegerField(min_value=1, widget=forms.NumberInput(attrs={"step": "1"}))

    class Meta:
        model = SalesOrderItem
        fields = ["product", "quantity"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = Q(pk=self.instance.product_id) if self.instance.product_id else Q(pk__in=[])
        self.fields["product"].queryset = with_stock_quantity(
            Product.objects.filter(Q(is_active=True) | current)
        ).order_by("name")

    def clean(self):
        cleaned = super().clean()
        product = cleaned.get("product")
        if product is not None:
            # Price snapshot: the product's selling price at the time this
            # draft line is saved. Not editable; frozen once confirmed.
            self.instance.unit_price = product.selling_price
        return cleaned


class BaseSalesItemFormSet(forms.BaseInlineFormSet):
    def get_unique_error_message(self, unique_check):
        if "product" in unique_check:
            return "Each product can appear only once on a sales order. Combine the duplicate rows."
        return super().get_unique_error_message(unique_check)


SalesItemFormSet = forms.inlineformset_factory(
    SalesOrder,
    SalesOrderItem,
    form=SalesOrderItemForm,
    formset=BaseSalesItemFormSet,
    extra=3,
    can_delete=True,
)


class CancelForm(forms.Form):
    reason = forms.CharField(required=False, max_length=200,
                             widget=forms.TextInput(attrs={"class": "form-control form-control-sm",
                                                           "placeholder": "Reason (optional)"}))
