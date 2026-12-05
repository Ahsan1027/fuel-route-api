from django.urls import path

from . import views

urlpatterns = [
    path("api/health/", views.HealthView.as_view(), name="health"),
    path("api/route/", views.RouteView.as_view(), name="route"),
    path("api/route/map/", views.RouteMapView.as_view(), name="route-map"),
]
