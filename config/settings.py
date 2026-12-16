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


def num_proxies():
    """Parse the trusted reverse-proxy hop count for DRF throttling."""
    raw = os.getenv("DJANGO_NUM_PROXIES")
    if raw is None or raw == "":
        return 0
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"DJANGO_NUM_PROXIES must be a non-negative integer, got {raw!r}."
        ) from exc
    if value < 0:
        raise ValueError(
            f"DJANGO_NUM_PROXIES must be a non-negative integer, got {raw!r}."
        )
    return value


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
    "NUM_PROXIES": num_proxies(),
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
OSRM_URL = os.getenv("OSRM_URL", "https://routing.openstreetmap.de/routed-car").rstrip(
    "/"
)
OSRM_INTERVAL = 1.0 if "routing.openstreetmap.de" in OSRM_URL else 0.0

PHOTON_URL = os.getenv("PHOTON_URL", "https://photon.komoot.io").rstrip("/")
