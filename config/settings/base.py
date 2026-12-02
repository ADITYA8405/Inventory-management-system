"""
Settings shared by every environment.

Environment-specific modules (development.py, production.py) import
everything from here and override only what differs. Secrets and
machine-specific values come from environment variables, optionally loaded
from a local `.env` file.
"""

from datetime import timedelta
from pathlib import Path

import environ

# config/settings/base.py -> project root is three levels up.
BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

# Load .env if present. Variables already set in the real environment win
# (read_env does not overwrite), which is how Docker Compose overrides
# DB_HOST=db while local development keeps DB_HOST=127.0.0.1.
environ.Env.read_env(BASE_DIR / ".env")


# --- Core -------------------------------------------------------------------

# Required in every environment: no fallback, so a missing key fails loudly
# instead of silently running with a known/insecure value.
SECRET_KEY = env("DJANGO_SECRET_KEY")

# Safe default; development.py turns it on explicitly.
DEBUG = False

ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])


# --- Applications -----------------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party
    "axes",
    # Local apps
    "apps.accounts",
    "apps.products",
    "apps.parties",
    "apps.purchasing",
    "apps.inventory",
    "apps.sales",
    "apps.dashboard",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Must stay last: turns a locked-out login into the lockout response.
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        # Project-wide templates (base layout, shared partials). App-specific
        # templates live in each app's templates/ directory.
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"


# --- Authentication ---------------------------------------------------------

# Must be set before the first migration; changing it later is very painful.
AUTH_USER_MODEL = "accounts.User"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

# Axes first: it refuses locked-out username + IP pairs before Django checks
# the password. ModelBackend then authenticates as before (same hashing).
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]


# --- Login throttling (django-axes 9.1) ---------------------------------------
# Covers every login that goes through django.contrib.auth.authenticate():
# /accounts/login/ and /admin/login/. Attempts are stored in PostgreSQL
# (database handler), so all workers and containers share the same counts.

AXES_HANDLER = "axes.handlers.database.AxesDatabaseHandler"  # not the cache handler
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)  # temporary: no permanent lockouts
# Count failures per username + IP pair. Username-only would let anyone lock
# a colleague out; IP-only would lock out a whole office behind one address.
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True  # a successful login clears that pair's failures
# Attempts made while locked out don't restart the 15 minutes, so the
# lockout ends 15 minutes after it began even if the user keeps retrying.
AXES_RESET_COOL_OFF_ON_FAILURE_DURING_LOCKOUT = False
AXES_HTTP_RESPONSE_CODE = 429
AXES_LOCKOUT_TEMPLATE = "accounts/locked_out.html"
# Client IP: the connection address, unless trusted proxies are configured
# (DJANGO_TRUSTED_PROXY_COUNT). Client-supplied X-Forwarded-For is never
# trusted on its own. See apps/accounts/client_ip.py.
AXES_CLIENT_IP_CALLABLE = "apps.accounts.client_ip.get_client_ip"
TRUSTED_PROXY_COUNT = env.int("DJANGO_TRUSTED_PROXY_COUNT", default=0)


# --- Sessions -----------------------------------------------------------------
# Database sessions (Django default). Ten hours from sign-in, roughly a
# working shift, whatever the browser does. The cookie is also a browser-
# session cookie, but browsers that restore tabs can keep it after a restart,
# so the 10-hour server-side expiry is the limit that really counts.
# HttpOnly and SameSite=Lax stay at Django's defaults; the Secure flag is set
# in production.py. Django rotates the session key at login and invalidates
# sessions when a password changes.
SESSION_COOKIE_AGE = 60 * 60 * 10  # 36000 seconds
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_SAVE_EVERY_REQUEST = False  # expiry counts from sign-in, not last activity

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# --- Database (PostgreSQL via psycopg 3) -------------------------------------

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DB_NAME"),
        "USER": env("DB_USER"),
        "PASSWORD": env("DB_PASSWORD"),
        # 127.0.0.1 for a locally installed PostgreSQL; compose.yaml sets "db".
        "HOST": env("DB_HOST", default="127.0.0.1"),
        "PORT": env("DB_PORT", default="5432"),
        # Reuse connections for up to 60s instead of reconnecting per request.
        "CONN_MAX_AGE": env.int("DB_CONN_MAX_AGE", default=60),
        "CONN_HEALTH_CHECKS": True,
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# --- Internationalization ---------------------------------------------------

LANGUAGE_CODE = "en-us"
# The business runs in India: "today", month boundaries in reports and the
# default order date all follow this zone. Timestamps are still stored in UTC
# (USE_TZ) and converted for display and date calculations. Override with
# DJANGO_TIME_ZONE (an IANA name, e.g. "Asia/Kolkata", "UTC").
TIME_ZONE = env("DJANGO_TIME_ZONE", default="Asia/Kolkata")
USE_I18N = True
USE_TZ = True


# --- Static and media files -------------------------------------------------

STATIC_URL = "static/"
# Source assets checked into the repo (CSS, JS, images).
STATICFILES_DIRS = [BASE_DIR / "static"]
# Where `collectstatic` gathers everything for production serving.
STATIC_ROOT = BASE_DIR / "staticfiles"

# User-uploaded files (e.g. product images later). Not tracked in Git.
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
