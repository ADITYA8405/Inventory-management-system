"""
Money display helpers.

    {% load money %}
    {{ product.selling_price|inr }}    ->  ₹1,23,456.50

Formatting only: values stay Decimal throughout (no float conversion), and
stored values are never changed.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template

register = template.Library()

RUPEE = "₹"
CENT = Decimal("0.01")


def _group_indian(digits):
    """'12345678' -> '1,23,45,678' (last three digits, then pairs)."""
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    pairs = []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([head, *pairs, tail])


def format_inr(value, symbol=True):
    """Format a Decimal (or decimal string/int) as Indian rupees, 2 places."""
    if value is None or value == "":
        return ""
    try:
        amount = Decimal(str(value)) if not isinstance(value, Decimal) else value
        amount = amount.quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        return str(value)
    if not amount.is_finite():
        return str(value)
    sign = "-" if amount < 0 else ""
    whole, fraction = f"{abs(amount):.2f}".split(".")
    return f"{sign}{RUPEE if symbol else ''}{_group_indian(whole)}.{fraction}"


@register.filter
def inr(value):
    return format_inr(value)
