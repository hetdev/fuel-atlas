import os
import stat
from pathlib import Path
from secrets import token_urlsafe

BASE_DIR = Path(__file__).resolve().parent.parent


def secret_key():
    """Keep one random key so links with selected places survive a restart."""
    if key := os.getenv("DJANGO_SECRET_KEY"):
        return key
    path = BASE_DIR / "data" / ".cache" / "secret_key"
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        try:
            if stat.S_IMODE(path.stat().st_mode) & 0o077:
                os.chmod(path, 0o600)
            if key := path.read_text(encoding="utf-8").strip():
                return key
        except FileNotFoundError:
            pass

        key = token_urlsafe(48)
        tmp_path = path.parent / f".secret_key.{os.getpid()}.{token_urlsafe(8)}.tmp"
        try:
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(key)
            os.chmod(tmp_path, 0o600)
            try:
                os.link(tmp_path, path)
                return key
            except FileExistsError:
                if stat.S_IMODE(path.stat().st_mode) & 0o077:
                    os.chmod(path, 0o600)
                if existing := path.read_text(encoding="utf-8").strip():
                    return existing
                os.replace(tmp_path, path)
                return key
        finally:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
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
OSRM_URL = os.getenv("OSRM_URL", "https://routing.openstreetmap.de/routed-car").rstrip(
    "/"
)
OSRM_INTERVAL = 1.0 if "routing.openstreetmap.de" in OSRM_URL else 0.0

PHOTON_URL = os.getenv("PHOTON_URL", "https://photon.komoot.io").rstrip("/")
