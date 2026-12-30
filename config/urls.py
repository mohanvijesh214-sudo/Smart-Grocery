"""Root URL configuration for Smart Grocery Management System."""
from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from django.views.generic import RedirectView


def health_check(_request):
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("health", health_check, name="health_no_slash"),
    path("health/", health_check, name="health"),
    path("admin/", admin.site.urls),
    path("accounts/login/", RedirectView.as_view(pattern_name="login", permanent=False)),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", include("grocery.urls")),
]
