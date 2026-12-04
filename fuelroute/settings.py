import os
from pathlib import Path
from secrets import token_urlsafe

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or token_urlsafe(48)
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
ROOT_URLCONF = "fuelroute.urls"
INSTALLED_APPS = ["django.contrib.staticfiles", "fuelroute"]
MIDDLEWARE = ["django.middleware.security.SecurityMiddleware", "fuelroute.middleware.TripGZipMiddleware", "django.middleware.common.CommonMiddleware"]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
}]
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DATA_UPLOAD_MAX_MEMORY_SIZE = 16_384
CACHES = {
    "default": {
        "LOCATION": "fuelroute-routes",
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "TIMEOUT": 3_600,
        "OPTIONS": {"MAX_ENTRIES": 128},
    },
    "trip_responses": {
        "LOCATION": "fuelroute-responses",
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "TIMEOUT": 300,
        "OPTIONS": {"MAX_ENTRIES": 24},
    },
    "trip_gzip": {
        "LOCATION": "fuelroute-trip-gzip",
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "TIMEOUT": 300,
        "OPTIONS": {"MAX_ENTRIES": 24},
    },
    "geocodes": {
        "LOCATION": "fuelroute-geocodes",
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "TIMEOUT": 86_400,
        "OPTIONS": {"MAX_ENTRIES": 1024},
    },
}
ASSESSMENT_CSV = DATA_DIR / "fuel-prices-for-be-assessment.csv"
FUEL_CSV = Path(os.environ.get(
    "FUEL_CSV", str(ASSESSMENT_CSV if ASSESSMENT_CSV.exists() else DATA_DIR / "sample-prices.csv")
))
OSRM_URL = os.environ.get(
    "OSRM_URL", "https://routing.openstreetmap.de/routed-car/route/v1/driving"
).rstrip("/")
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
UPSTREAM_TIMEOUT = 10
