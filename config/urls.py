"""Root URL configuration."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from apps.dashboard.views import dashboard

urlpatterns = [
    path("", dashboard, name="home"),
    path("accounts/", include("apps.accounts.urls")),
    path("products/", include("apps.products.urls")),
    path("parties/", include("apps.parties.urls")),
    path("purchasing/", include("apps.purchasing.urls")),
    path("sales/", include("apps.sales.urls")),
    path("inventory/", include("apps.inventory.urls")),
    path("reports/", include("apps.dashboard.urls")),
    path("admin/", admin.site.urls),
]

if settings.DEBUG:
    # Serve uploaded media in development only; production needs a real
    # file server or object storage for media.
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
