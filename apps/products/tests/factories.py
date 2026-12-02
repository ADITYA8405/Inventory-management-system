from decimal import Decimal

from apps.products.models import Category, Product


def make_category(name="Beverages", **extra):
    return Category.objects.create(name=name, **extra)


def make_product(sku="SKU-1", category=None, **extra):
    data = {
        "name": f"Product {sku}",
        "cost_price": Decimal("5.00"),
        "selling_price": Decimal("8.50"),
    }
    data.update(extra)
    return Product.objects.create(sku=sku, category=category or make_category(f"Cat for {sku}"), **data)
