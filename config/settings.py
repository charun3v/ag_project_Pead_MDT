import os
import secrets
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')


def _load_or_create_local_secret_key():
    """Reads DJANGO_SECRET_KEY from environment or a local untracked .secret_key file."""
    env_key = os.environ.get('DJANGO_SECRET_KEY', '').strip()
    if env_key:
        return env_key
    key_file = BASE_DIR / '.secret_key'
    if key_file.exists():
        stored = key_file.read_text(encoding='utf-8').strip()
        if stored:
            return stored
    generated = secrets.token_urlsafe(50)
    key_file.write_text(generated, encoding='utf-8')
    return generated


SECRET_KEY = _load_or_create_local_secret_key()

DEBUG = os.environ.get('DJANGO_DEBUG', 'False').lower() in ('1', 'true', 'yes')

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get('DJANGO_ALLOWED_HOSTS', '127.0.0.1,localhost').split(',')
    if h.strip()
]

_trusted_origins = os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS', '').strip()
if _trusted_origins:
    CSRF_TRUSTED_ORIGINS = [o.strip() for o in _trusted_origins.split(',') if o.strip()]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # MDT Application
    'mdt.apps.MdtConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'mdt.middleware.InactivityTimeoutMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'mdt.context_processors.role_permissions_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database: PostgreSQL recommended for hospital LAN / up to 1000 concurrent users;
# falls back to SQLite (WAL + busy_timeout=30s) when PG_DB is not set.
if os.environ.get('PG_DB'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ.get('PG_DB', 'pead_mdt'),
            'USER': os.environ.get('PG_USER', 'pead_mdt_user'),
            'PASSWORD': os.environ.get('PG_PASSWORD', ''),
            'HOST': os.environ.get('PG_HOST', '127.0.0.1'),
            'PORT': os.environ.get('PG_PORT', '5432'),
            'CONN_MAX_AGE': int(os.environ.get('PG_CONN_MAX_AGE', '60')),
            'CONN_HEALTH_CHECKS': True,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
            'OPTIONS': {
                'timeout': 30,
            },
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 8},
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

URL_PREFIX = os.environ.get('DJANGO_URL_PREFIX', os.environ.get('URL_PREFIX', '')).strip().rstrip('/')
if URL_PREFIX and not URL_PREFIX.startswith('/'):
    URL_PREFIX = '/' + URL_PREFIX

if URL_PREFIX:
    FORCE_SCRIPT_NAME = URL_PREFIX
    STATIC_URL = f'{URL_PREFIX}/static/'
    MEDIA_URL = f'{URL_PREFIX}/media/'
    SESSION_COOKIE_PATH = f'{URL_PREFIX}/'
    CSRF_COOKIE_PATH = f'{URL_PREFIX}/'
else:
    STATIC_URL = '/static/'
    MEDIA_URL = '/media/'

STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
WHITENOISE_USE_FINDERS = True

MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'login'
CSRF_FAILURE_VIEW = 'mdt.views.csrf_failure_view'

# Session & Cookie Hardening (shared clinical workstations; unique names avoid cross-port localhost collisions)
SESSION_COOKIE_NAME = os.environ.get('DJANGO_SESSION_COOKIE_NAME', 'pead_mdt_sessionid')
CSRF_COOKIE_NAME = os.environ.get('DJANGO_CSRF_COOKIE_NAME', 'pead_mdt_csrftoken')
SESSION_COOKIE_AGE = int(os.environ.get('DJANGO_SESSION_AGE', '300'))  # 5 minutes inactivity timeout
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'

if os.environ.get('DJANGO_HTTPS', 'False').lower() in ('1', 'true', 'yes'):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_HSTS_SECONDS = int(os.environ.get('DJANGO_HSTS_SECONDS', '0'))
    if SECURE_HSTS_SECONDS:
        SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    _auto_https_origins = [
        f'https://{h}' for h in ALLOWED_HOSTS if h and h != '*'
    ]
    CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(
        (globals().get('CSRF_TRUSTED_ORIGINS') or []) + _auto_https_origins
    ))

# Optional AI Clinical Document Intelligence Service (AI-CDIS) integration.
# When AI_CDIS_ENABLED=False (or unreachable), Pead MDT operates 100% standalone.
AI_CDIS_ENABLED = os.environ.get('AI_CDIS_ENABLED', 'False').lower() in ('1', 'true', 'yes')
AI_CDIS_BASE_URL = os.environ.get('AI_CDIS_BASE_URL', 'http://127.0.0.1:8001').rstrip('/')
AI_CDIS_APP_ID = os.environ.get('AI_CDIS_APP_ID', 'pead-mdt')
AI_CDIS_SECRET = os.environ.get('AI_CDIS_SECRET', '')
AI_CDIS_JWT_ISSUER = os.environ.get('AI_CDIS_JWT_ISSUER', 'ai-cdis.local')
AI_CDIS_JWT_AUDIENCE = os.environ.get('AI_CDIS_JWT_AUDIENCE', 'hospital-apps')
AI_CDIS_TIMEOUT_SECONDS = float(os.environ.get('AI_CDIS_TIMEOUT_SECONDS', '4.0'))
AI_CDIS_CIRCUIT_BREAKER_SECONDS = int(os.environ.get('AI_CDIS_CIRCUIT_BREAKER_SECONDS', '30'))
