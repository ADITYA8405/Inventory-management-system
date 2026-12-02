import datetime

from django import forms

from apps.products.forms import BootstrapFormMixin

from .services import Period, month_period

# Reject absurd dates (typos such as year 0202 or 20250) instead of querying them.
MIN_DATE = datetime.date(2000, 1, 1)
MAX_DATE = datetime.date(2100, 12, 31)


class DateRangeForm(BootstrapFormMixin, forms.Form):
    """
    GET filter for a report period (inclusive). With no parameters at all
    the report shows the current month; a field submitted empty leaves that
    side of the range open. Invalid input never reaches a query: the
    report falls back to the current month and shows the errors.
    """

    start = forms.DateField(label="From", required=False,
                            widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    end = forms.DateField(label="To", required=False,
                          widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))

    def __init__(self, params, *args, date_label="Date", **kwargs):
        self.defaulted = not ("start" in params or "end" in params)
        default = month_period()
        if self.defaulted:
            params = {"start": default.start.isoformat(), "end": default.end.isoformat()}
        super().__init__(params, *args, **kwargs)
        # Say which date is filtered, e.g. "Confirmation date from".
        self.date_label = date_label
        self.fields["start"].label = f"{date_label} from"
        self.fields["end"].label = f"{date_label} to"

    def _check_bounds(self, field):
        value = self.cleaned_data.get(field)
        if value and not (MIN_DATE <= value <= MAX_DATE):
            raise forms.ValidationError(
                f"Enter a date between {MIN_DATE:%d %b %Y} and {MAX_DATE:%d %b %Y}.")
        return value

    def clean_start(self):
        return self._check_bounds("start")

    def clean_end(self):
        return self._check_bounds("end")

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("start"), cleaned.get("end")
        if start and end and start > end:
            raise forms.ValidationError("The start date must be on or before the end date.")
        return cleaned

    @property
    def period(self):
        """The validated Period, or the current month when the input is invalid."""
        if self.is_valid():
            return Period(self.cleaned_data["start"], self.cleaned_data["end"])
        return month_period()
