"""Django settings for the Fuel Route API."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [h.strip() for h in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.staticfiles",
    "rest_framework",
    "route_planner",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "fuel-route-api",
        "TIMEOUT": 60 * 60 * 6,  # cached routes live 6 hours
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
    "EXCEPTION_HANDLER": "route_planner.exceptions.api_exception_handler",
}

# --- Fuel route planner settings -------------------------------------------
ROUTING = {
    # "ors" = OpenRouteService (needs ORS_API_KEY), "osrm" = public OSRM server (no key).
    "PROVIDER": os.getenv("ROUTING_PROVIDER", "ors" if os.getenv("ORS_API_KEY") else "osrm").lower(),
    "ORS_API_KEY": os.getenv("ORS_API_KEY", ""),
    # api.openrouteservice.org was retired on 2026-04-28; this is the current base URL.
    "ORS_BASE_URL": os.getenv("ORS_BASE_URL", "https://api.heigit.org/openrouteservice"),
    "ORS_PROFILE": os.getenv("ORS_PROFILE", "driving-car"),
    "OSRM_BASE_URL": os.getenv("OSRM_BASE_URL", "https://router.project-osrm.org"),
    "TIMEOUT_SECONDS": float(os.getenv("ROUTING_TIMEOUT_SECONDS", "20")),
}

# Start/finish lookup. Coordinates and "City, ST" are resolved offline (0 API calls).
# Only free-form addresses fall back to Nominatim (1 extra call each, cached).
GEOCODER = {
    "FALLBACK_ENABLED": env_bool("GEOCODER_FALLBACK_ENABLED", True),
    "NOMINATIM_URL": os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search"),
    "USER_AGENT": os.getenv("GEOCODER_USER_AGENT", "fuel-route-api/1.0"),
    "TIMEOUT_SECONDS": float(os.getenv("GEOCODER_TIMEOUT_SECONDS", "10")),
    # A coordinate counts as "in the USA" if a US town is within this many miles.
    "MAX_MILES_FROM_US_PLACE": float(os.getenv("MAX_MILES_FROM_US_PLACE", "30")),
}

VEHICLE = {
    "MAX_RANGE_MILES": float(os.getenv("VEHICLE_MAX_RANGE_MILES", "500")),
    "MILES_PER_GALLON": float(os.getenv("VEHICLE_MPG", "10")),
}

FUEL_PLAN = {
    # A station counts as "on the route" if it is within this many miles of the road.
    "MAX_OFF_ROUTE_MILES": float(os.getenv("MAX_OFF_ROUTE_MILES", "5")),
    # Each extra stop must save at least this much to be worth it (0 = cheapest possible plan).
    "STOP_PENALTY_USD": float(os.getenv("STOP_PENALTY_USD", "5")),
    # "Start empty" mode: the first fill-up must be within this many miles of the start.
    "FIRST_STOP_WITHIN_MILES": float(os.getenv("FIRST_STOP_WITHIN_MILES", "25")),
}
