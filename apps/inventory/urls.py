from django.urls import path

from . import views

app_name = "inventory"

urlpatterns = [
    path("", views.stock_list, name="stock_list"),
    path("<int:pk>/", views.stock_detail, name="stock_detail"),
    path("<int:pk>/adjust/", views.stock_adjust, name="stock_adjust"),
]
