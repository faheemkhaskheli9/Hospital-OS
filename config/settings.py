import os
import sys
import warnings
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEV_SECRET_KEY = "dev-only-change-this-key"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", DEV_SECRET_KEY)
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
if not DEBUG and SECRET_KEY == DEV_SECRET_KEY:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY to a unique secret when DJANGO_DEBUG=0.")
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "hospitals",
    "patients",
    "opd",
    "ipd",
    "lab",
    "pharmacy",
    "billing",
]
MIDDLEWARE = [
    "config.ops.TrustedProxyMiddleware",
    "config.ops.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "hospitals.middleware.CurrentHospitalMiddleware",
    "accounts.middleware.AccountSecurityMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
        "lab.context_processors.critical_results",
        "lab.context_processors.amended_results",
        "ipd.context_processors.allergy_review",
    ]},
}]
WSGI_APPLICATION = "config.wsgi.application"

# Database. SQLite for local development; set DB_ENGINE to PostgreSQL for production and CI.
DB_ENGINE = os.environ.get("DB_ENGINE", "django.db.backends.sqlite3")
if DB_ENGINE.endswith("sqlite3"):
    DATABASES = {"default": {"ENGINE": DB_ENGINE, "NAME": os.environ.get("DB_NAME", BASE_DIR / "db.sqlite3")}}
else:
    DATABASES = {"default": {
        "ENGINE": DB_ENGINE,
        "NAME": os.environ.get("DB_NAME", ""),
        "USER": os.environ.get("DB_USER", ""),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", ""),
        "PORT": os.environ.get("DB_PORT", ""),
        "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "60")),
    }}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Karachi"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = Path(os.environ.get("DJANGO_STATIC_ROOT", BASE_DIR / "staticfiles"))
# Static files are served by WhiteNoise from STATIC_ROOT (run collectstatic on deploy). Hashed names in
# production for long caching; plain names in development and tests, which never run collectstatic.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage" if DEBUG
                    else "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
# Sign-in throttling (accounts.forms): a username is refused for LOGIN_LOCKOUT_MINUTES after this many
# failures in that window (since its last success); an address after LOGIN_LOCKOUT_IP_ATTEMPTS.
LOGIN_LOCKOUT_ATTEMPTS = int(os.environ.get("LOGIN_LOCKOUT_ATTEMPTS", "5"))
LOGIN_LOCKOUT_IP_ATTEMPTS = int(os.environ.get("LOGIN_LOCKOUT_IP_ATTEMPTS", "30"))
LOGIN_LOCKOUT_MINUTES = int(os.environ.get("LOGIN_LOCKOUT_MINUTES", "15"))
# Roles that must use an authenticator app at sign-in (superusers always do when this is not empty).
# Admins by default in production; off in development unless set (DJANGO_2FA_ROLES="admin,billing").
TWO_FACTOR_ROLES = [r.strip() for r in os.environ.get("DJANGO_2FA_ROLES", "" if DEBUG else "admin").split(",") if r.strip()]
# /admin/ (Django admin, superusers only); set DJANGO_ADMIN_ENABLED=0 to remove it.
ADMIN_ENABLED = os.environ.get("DJANGO_ADMIN_ENABLED", "1") == "1"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"
# Audit events older than this move to an archive file (manage.py archive_audit_log).
AUDIT_RETENTION_DAYS = int(os.environ.get("AUDIT_RETENTION_DAYS", "730"))
# Where /audit/retention/ writes archive files; keep it off the web root and in the backup set.
AUDIT_ARCHIVE_DIR = Path(os.environ.get("AUDIT_ARCHIVE_DIR", BASE_DIR / "audit-archives"))

# Patient data: sessions end with the browser and after 8 idle hours.
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SECURE_SSL_REDIRECT", "1") == "1"
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_SECURE_HSTS_SECONDS", "0"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get("DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS", "0") == "1"
    SECURE_HSTS_PRELOAD = os.environ.get("DJANGO_SECURE_HSTS_PRELOAD", "0") == "1"
    if os.environ.get("DJANGO_TRUST_X_FORWARDED_PROTO", "0") == "1":
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

if DEBUG:  # development and tests serve static files from the apps, so an empty STATIC_ROOT is expected
    warnings.filterwarnings("ignore", message="No directory at")

# Only behind our own proxy (docker-compose sets it): take the client address from X-Forwarded-For's last entry.
# Never set it when clients reach the app directly, or anyone could choose the address they are logged under.
TRUST_X_FORWARDED_FOR = os.environ.get("DJANGO_TRUST_X_FORWARDED_FOR", "0") == "1"

# The load balancer probes /healthz/ over plain HTTP.
SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]

# Logs go to stdout (the container runtime collects them), one line per record with the request id.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": "config.ops.RequestIdFilter"}},
    "formatters": {"line": {"format": "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "filters": ["request_id"], "formatter": "line"}},
    # quiet under `manage.py test`, whose 403/404 checks would otherwise fill the output
    "root": {"handlers": ["console"], "level": os.environ.get("DJANGO_LOG_LEVEL", "CRITICAL" if sys.argv[1:2] == ["test"] else "INFO")},
    "loggers": {"django.db.backends": {"level": "WARNING"}},
}

# Error tracking: only with SENTRY_DSN; events are scrubbed of request data and users (config/ops.py).
if os.environ.get("SENTRY_DSN"):
    from config.ops import init_sentry

    init_sentry(os.environ["SENTRY_DSN"], os.environ.get("SENTRY_ENVIRONMENT", "production"), os.environ.get("APP_RELEASE", ""))
