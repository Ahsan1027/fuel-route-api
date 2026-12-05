from django.urls import path
from django.views.generic import RedirectView

from . import views

urlpatterns = [
    # The home page opens the map planner (with a form to plan a trip).
    path("", RedirectView.as_view(pattern_name="route-map", permanent=False), name="home"),
    path("api/health/", views.HealthView.as_view(), name="health"),
    path("api/route/", views.RouteView.as_view(), name="route"),
    path("api/route/map/", views.RouteMapView.as_view(), name="route-map"),
]
