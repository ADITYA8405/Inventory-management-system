import datetime
from decimal import Decimal
from unittest import mock

from django.utils import timezone

from apps.inventory.models import StockBalance
from apps.parties.models import Customer
from apps.purchasing.services import receive_purchase_order
from apps.purchasing.tests.factories import make_order, make_product, make_supplier
from apps.sales.models import SalesOrder, SalesOrderItem
from apps.sales.services import confirm_sales_order


def make_customer(name="Asha Patel", **extra):
    return Customer.objects.create(name=name, **extra)


def add_stock(product, quantity, user):
    """Put stock on hand the real way: submit and fully receive a purchase order."""
    order = make_order(user, supplier=make_supplier(f"Supplier for {product.sku}"),
                       lines=[(product, quantity)], submit=True)
    receive_purchase_order(order, {order.items.get().pk: quantity}, user)


def stock_of(product):
    balance = StockBalance.objects.filter(product=product).first()
    return balance.quantity if balance else 0


def local_time(day, hour=12, minute=0):
    """An aware datetime on `day` at hour:minute in the configured time zone."""
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour, minute)))


def confirm_at(order, user, when):
    """Confirm through the real service with the clock set to `when` (aware datetime)."""
    with mock.patch("django.utils.timezone.now", return_value=when):
        confirm_sales_order(order, user)
    order.refresh_from_db()
    return order


def make_sale(user, customer=None, lines=(), confirm=False, confirm_on=None, **extra):
    """
    lines: iterable of (product, quantity). unit_price is the product's
    selling price (the snapshot rule). customer=None is a walk-in sale.
    confirm_on: a date; confirms the sale at local noon that day (so
    confirmed_at is that day) and, unless given, uses it as the order date.
    """
    if confirm_on is not None:
        extra.setdefault("order_date", confirm_on)
    order = SalesOrder.objects.create(customer=customer, created_by=user, **extra)
    for product, quantity in lines:
        SalesOrderItem.objects.create(sales_order=order, product=product, quantity=quantity,
                                      unit_price=product.selling_price)
    if confirm_on is not None:
        confirm_at(order, user, local_time(confirm_on))
    elif confirm:
        confirm_sales_order(order, user)
        order.refresh_from_db()
    return order


__all__ = ["Decimal", "add_stock", "confirm_at", "local_time", "make_customer", "make_product",
           "make_sale", "stock_of"]
