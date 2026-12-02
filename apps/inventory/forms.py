from django import forms

from apps.products.forms import BootstrapFormMixin

from .services import Adjustment

MAX_ADJUSTMENT = 1_000_000


class StockAdjustmentForm(BootstrapFormMixin, forms.Form):
    """
    Input for apps.inventory.services.adjust_stock(), which re-validates
    everything under row locks. Not a ModelForm: stock is never edited
    directly.
    """

    direction = forms.ChoiceField(label="Adjustment", choices=Adjustment.choices)
    quantity = forms.IntegerField(
        min_value=1, max_value=MAX_ADJUSTMENT,
        widget=forms.NumberInput(attrs={"step": "1"}),
        help_text="Number of units to add or remove (a whole number greater than zero).",
    )
    reason = forms.CharField(
        max_length=500, widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Required. Recorded on the stock ledger, e.g. “Stock count correction” or “Damaged in storage”.",
    )
    # The stock level shown on the form: if it changed before submission,
    # the adjustment is refused so it isn't based on a stale figure.
    expected_quantity = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
