import os
from pathlib import Path
from secrets import token_urlsafe

BASE_DIR = Path(__file__).resolve().parent.parent


def secret_key():
    """Keep one random key so links with selected places survive a restart."""
    if key := os.getenv("DJANGO_SECRET_KEY"):
        return key
    path = BASE_DIR / "data" / ".cache" / "secret_key"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+") as file:
            file.seek(0)
            key = file.read()
            if not key:
                key = token_urlsafe(48)
                file.write(key)
        return key
    except OSError:
        # Unwritable checkout: links then last for this process only.
        return token_urlsafe(48)


SECRET_KEY = secret_key()
DEBUG = os.getenv("DJANGO_DEBUG") == "1"
ALLOWED_HOSTS = os.getenv("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost,[::1]").split(
    ","
)
ROOT_URLCONF = "config.urls"
INSTALLED_APPS = ["rest_framework", "planner.apps.PlannerConfig"]
# Public, read-only JSON API. No auth models or session database are needed.
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
}
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [
    {"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}
]
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "default",
    },
    "throttle": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "throttle",
    },
}
OSRM_URL = os.getenv("OSRM_URL", "https://routing.openstreetmap.de/routed-car").rstrip(
    "/"
)
OSRM_INTERVAL = 1.0 if "routing.openstreetmap.de" in OSRM_URL else 0.0
OSRM_MAX_WAIT = float(os.getenv("OSRM_MAX_WAIT", "5.0"))

PHOTON_URL = os.getenv("PHOTON_URL", "https://photon.komoot.io").rstrip("/")
