from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("sales/", views.sales_report, name="sales_report"),
    path("purchases/", views.purchase_report, name="purchase_report"),
    path("inventory/", views.inventory_report, name="inventory_report"),
]
