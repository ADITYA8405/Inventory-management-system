from django.urls import path

from . import views

app_name = "purchasing"

urlpatterns = [
    path("", views.purchase_order_list, name="purchase_order_list"),
    path("new/", views.purchase_order_create, name="purchase_order_create"),
    path("<int:pk>/", views.purchase_order_detail, name="purchase_order_detail"),
    path("<int:pk>/edit/", views.purchase_order_edit, name="purchase_order_edit"),
    path("<int:pk>/submit/", views.purchase_order_submit, name="purchase_order_submit"),
    path("<int:pk>/receive/", views.purchase_order_receive, name="purchase_order_receive"),
]
