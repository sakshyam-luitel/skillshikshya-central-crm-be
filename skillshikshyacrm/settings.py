"""
Django settings for skillshikshyacrm project.

Generated skeleton for 'skillshikshyacrm'.
"""
from pathlib import Path
import os
from datetime import timedelta
from celery.schedules import crontab
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


# Celery

CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', 'redis://redis:6379/0')
CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', 'redis://redis:6379/0')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
# Beat times below are in UTC, whatever TIME_ZONE is.
CELERY_TIMEZONE = 'UTC'

CELERY_BEAT_SCHEDULE = {
    'send-followup-reminders-every-5-minutes': {
        'task': 'apps.lead.tasks.send_followup_reminders_task',
        'schedule': 300,  # every 5 minutes
    },
    # In-app alert (with a sound) for follow-ups still open after their time.
    'send-missed-followup-alerts-every-5-minutes': {
        'task': 'apps.lead.tasks.send_missed_followup_alerts_task',
        'schedule': 300,
    },
    # Follow-ups still open at 6 PM (or after their own later time) move to the next working day.
    'carry-over-missed-followups-every-5-minutes': {
        'task': 'apps.lead.tasks.carry_over_missed_followups_task',
        'schedule': 300,
    },
    # Bucket list: task reminders, and overdue notices (each once).
    'send-task-reminders-every-5-minutes': {
        'task': 'apps.tasks.tasks.send_task_reminders_task',
        'schedule': 300,
    },
    # Bucket list morning summary in the bell: daily at UTC 03:15 == NPT 09:00.
    'send-task-summary-daily': {
        'task': 'apps.tasks.tasks.send_task_summary_task',
        'schedule': crontab(hour=3, minute=15),
    },
    # Payment reminders: daily at UTC 03:15 == NPT 09:00. Off until turned on
    # in Django Admin -> Lead -> Payment reminder settings.
    'send-payment-reminders-daily': {
        'task': 'apps.lead.tasks.send_payment_reminders_task',
        'schedule': crontab(hour=3, minute=15),
    },
    # Orbit chat: new contacts with a phone number become leads. Off until
    # turned on in Settings › Orbit chat. Every 5 minutes over the last 2 days,
    # and nightly at UTC 20:45 == NPT 02:30 over the last 30 days.
    'poll-orbitchat-leads': {
        'task': 'apps.orbitchat.tasks.poll_orbitchat_leads_task',
        'schedule': 300,
    },
    'recheck-orbitchat-leads-nightly': {
        'task': 'apps.orbitchat.tasks.poll_orbitchat_leads_task',
        'schedule': crontab(hour=20, minute=45),
        'kwargs': {'days': 30},
    },
    # Online fee payments Fonepay signed as paid but couldn't confirm yet.
    'recheck-online-payments': {
        'task': 'apps.lead.tasks.recheck_online_payments_task',
        'schedule': 600,
    },
    # Voice note recordings that no voice note points to: nightly at
    # UTC 20:15 == NPT 02:00, when nobody is recording. See apps/lead/voice_sweep.py.
    'sweep-voice-note-files-nightly': {
        'task': 'apps.lead.tasks.sweep_voice_note_files_task',
        'schedule': crontab(hour=20, minute=15),
    },
}


# Email

EMAIL_BACKEND = os.environ.get('EMAIL_BACKEND', 'django.core.mail.backends.smtp.EmailBackend')
# SMTP goes through the server saved on the CRM Settings page (falls back to
# the values below). Console/test backends are left as they are.
if EMAIL_BACKEND == 'django.core.mail.backends.smtp.EmailBackend':
    EMAIL_BACKEND = 'apps.global_config.mail.SavedSettingsEmailBackend'
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', 587))
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', 'True').lower() in ('true', '1', 'yes')
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'Skill Shikshya <noreply@skillshikshya.com>')

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent


# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/stable/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.environ.get('SECRET_KEY', 'django-insecure-change-me')
# Encrypts passwords and keys saved on the Settings page. Uses SECRET_KEY when blank.
SETTINGS_ENCRYPTION_KEY = os.environ.get('SETTINGS_ENCRYPTION_KEY', '')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = os.environ.get('DEBUG', 'True').lower() in ('true', '1', 'yes')

if DEBUG:
    ALLOWED_HOSTS = ['*']
else:
    ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')

# Sign-in cookies are sent over HTTPS only, unless DEBUG is on (local http).
AUTH_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # Third-party
    'corsheaders',
    'django_filters',
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    # Project apps
    'apps.account',
    'apps.branch',
    'apps.callminutes',
    'apps.course',
    'apps.global_config',
    'apps.invoices',
    'apps.lead',
    'apps.leadreport',
    'apps.live',
    'apps.orbitchat',
    'apps.workspace',
    'apps.student',
    'apps.tasks',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'apps.workspace.middleware.WorkspaceMiddleware',
    'apps.live.middleware.LiveMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'skillshikshyacrm.urls'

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
            ],
        },
    },
]

WSGI_APPLICATION = 'skillshikshyacrm.wsgi.application'
ASGI_APPLICATION = 'skillshikshyacrm.asgi.application'


# Database
# https://docs.djangoproject.com/en/stable/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': os.environ.get('DB_ENGINE', 'django.db.backends.postgresql'),
        'NAME': os.environ.get('DB_NAME', 'skillshikshyacrm_db'),
        'USER': os.environ.get('DB_USER', 'skillshikshyacrm_user'),
        'PASSWORD': os.environ.get('DB_PASSWORD', 'skillshikshyacrm_pass'),
        'HOST': os.environ.get('DB_HOST', 'db'),
        'PORT': os.environ.get('DB_PORT', '5432'),
    }
}


# Password validation
# https://docs.djangoproject.com/en/stable/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/stable/topics/i18n/

LANGUAGE_CODE = 'en-us'

# Days, dates and reports follow Nepal time. Times are still stored in UTC.
TIME_ZONE = 'Asia/Kathmandu'


# Cache. Production sets CACHE_URL to Redis so every web worker shares one
# cache (the TidyCal bookings, for one). Without it each process keeps its own.

CACHE_URL = os.environ.get('CACHE_URL', '')
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.redis.RedisCache',
        'LOCATION': CACHE_URL,
        'KEY_PREFIX': 'crm',
    } if CACHE_URL else {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
    },
}

# Live updates (apps.live). The API, Celery and the realtime service pass
# messages through this Redis. Without it (tests) they stay in one process.
CHANNEL_LAYER_URL = os.environ.get('CHANNEL_LAYER_URL', '')
CHANNEL_LAYERS = {
    'default': {
        'BACKEND': 'channels_redis.core.RedisChannelLayer',
        'CONFIG': {
            # Each connection waits up to 5 s for a message; redis-py's own
            # default read timeout is also 5 s, which would drop it.
            'hosts': [{'address': CHANNEL_LAYER_URL, 'socket_timeout': 15, 'socket_connect_timeout': 5}],
            'prefix': 'crm-live',
        },
    } if CHANNEL_LAYER_URL else {
        'BACKEND': 'channels.layers.InMemoryChannelLayer',
    },
}

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/stable/howto/static-files/

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'mediafiles'

# Default primary key field type
# https://docs.djangoproject.com/en/stable/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_USER_MODEL = 'account.User'

FRONTEND_URL = os.environ.get('FRONTEND_URL', 'http://localhost:5173')

# Completion certificates are checked on the website, like the admin's:
# its verify page asks the CRM for a number the website doesn't have.
CERTIFICATE_VERIFY_URL = (
    os.environ.get('CERTIFICATE_VERIFY_URL') or 'https://skillshikshya.com/verify-certificates/'
)
# The website's API, asked whether a new certificate number is taken there
# already. Empty (local, tests): not asked.
CERTIFICATE_WEBSITE_API = os.environ.get('CERTIFICATE_WEBSITE_API', '')
# Google Chat space for certificate notices when none is saved on Settings › Certificate.
CERTIFICATE_CHAT_WEBHOOK_URL = os.environ.get('CERTIFICATE_CHAT_WEBHOOK_URL', '')

# Orbit chat API. The account is saved on Settings › Orbit chat; this only
# changes the address (for a local copy of Orbit chat, say).

ORBITCHAT_API_URL = os.environ.get('ORBITCHAT_API_URL') or 'https://workspace.orbitchat.ai'

# Public Skill Shikshya course catalog
PUBLIC_COURSE_API_URL = os.environ.get('PUBLIC_COURSE_API_URL', 'https://base.skillshikshya.com/api/course/')

# Invoice emails

INVOICE_LOGO_URL = os.environ.get(
    'INVOICE_LOGO_URL',
    'https://pub-3a712783614d44db9c5b349676a4cff8.r2.dev/uploads/converted_image.png',
)

PASSWORD_RESET_TIMEOUT = 900  # 15 minutes

# R2 (Cloudflare) Object Storage

R2_ACCESS_KEY_ID = os.environ.get('R2_ACCESS_KEY_ID', '')
R2_SECRET_ACCESS_KEY = os.environ.get('R2_SECRET_ACCESS_KEY', '')
R2_ACCOUNT_ID = os.environ.get('R2_ACCOUNT_ID', '')
R2_BUCKET_NAME = os.environ.get('R2_BUCKET_NAME', '')
R2_PUBLIC_URL = os.environ.get('PUBLIC_DEVELOPMENT_URL', '')
R2_ENDPOINT_URL = f'https://{os.environ.get("R2_ACCOUNT_ID", "")}.r2.cloudflarestorage.com'


# Django REST Framework
# https://www.django-rest-framework.org/

REST_FRAMEWORK = {
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'apps.account.authentication.CookieJWTAuthentication',
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PAGINATION_CLASS': 'apps.global_config.pagination.CustomPagination',
    'PAGE_SIZE': 10,
    'EXCEPTION_HANDLER': 'apps.global_config.exceptions.exception_handler',
    # Rate limits for sign in, password reset and the lead intake (apps/global_config/throttles.py).
    'NUM_PROXIES': int(os.environ['NUM_PROXIES']) if os.environ.get('NUM_PROXIES') else None,
    'DEFAULT_THROTTLE_RATES': {
        'login': '10/minute',
        'password_reset': '5/hour',
        'lead_intake': '120/hour',
        'fee_page': '300/hour',
        'fee_pay': '30/hour',
        'certificate_check': '120/hour',
    },
}

# The public lead intake (POST /api/public/lead-intake/) needs this value in an
# X-Intake-Token header. Unset: the intake only works while DEBUG is on.
LEAD_INTAKE_TOKEN = os.environ.get('LEAD_INTAKE_TOKEN', '')
# A second intake token, for the Google Forms script. Its own value, so it can
# be changed without touching the website's.
FORM_INTAKE_TOKEN = os.environ.get('FORM_INTAKE_TOKEN', '')

# TidyCal personal access token for the Online counseling page. The token saved
# on Settings › TidyCal wins over this one.
TIDYCAL_API_TOKEN = os.environ.get('TIDYCAL_API_TOKEN', '')


# SimpleJWT
# https://django-rest-framework-simplejwt.readthedocs.io/

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(hours=1),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
    'AUTH_TOKEN_CLASSES': ('rest_framework_simplejwt.tokens.AccessToken',),
    # Tokens carry a digest of the password; a password change ends them.
    'CHECK_REVOKE_TOKEN': True,
    'REVOKE_TOKEN_CLAIM': 'hash_password',
    # Cookie settings
    'AUTH_COOKIE': 'access_token',
    'AUTH_COOKIE_REFRESH': 'refresh_token',
    'AUTH_COOKIE_SECURE': AUTH_COOKIE_SECURE,
    'AUTH_COOKIE_HTTP_ONLY': True,
    'AUTH_COOKIE_SAMESITE': 'Lax',
    'AUTH_COOKIE_PATH': '/',
}


# CORS
# https://github.com/adamchainz/django-cors-headers

CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = [
    'http://localhost:3000',
    'http://localhost:5173',
    'http://127.0.0.1:3000',
    'http://127.0.0.1:5173',
]

if DEBUG:
    CORS_ALLOW_ALL_ORIGINS = True
