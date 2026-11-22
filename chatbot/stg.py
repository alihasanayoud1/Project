import logging
import os
import warnings
from pathlib import Path

from chatbot.redis_utils import build_redis_url
from chatbot.sentry_setup import init_sentry

warnings.filterwarnings("ignore")
warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=ResourceWarning)
import os
from pathlib import Path
from dotenv import load_dotenv
from chatbot.redis_utils import build_redis_url
from celery.schedules import crontab


# OpenTelemetry is initialised in chatbot/wsgi.py, chatbot/asgi.py and
# manage.py via chatbot.otel.init_telemetry() — BEFORE Django is imported
# so auto-instrumentation can patch Django, psycopg2, requests, etc.
OTEL_ENABLED = os.environ.get("OTEL_ENABLED", "").lower() in ("true", "1", "yes")

BASE_DIR = Path(__file__).resolve().parent.parent.parent

AZURE_OPENAI_KEY = os.getenv("AZURE_OPENAI_KEY")

MIN_HOURS_FOR_EVALUATION = float(os.getenv("MIN_HOURS_FOR_EVALUATION", 0.04))
EVALUATION_SCORING_ANSWERS = int(os.getenv("EVALUATION_SCORING_ANSWERS", 5))
OTHER_SESSION = int(os.getenv("OTHER_SESSION", 5))
FIRST_SESSION = int(os.getenv("FIRST_SESSION", 20))
ENABLE_TOOLS = os.getenv("ENABLE_TOOLS", "False") == "True"

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
VECTOR_STORE_ID = os.getenv("VECTOR_STORE_ID")
HF_TOKEN = os.getenv("HF_TOKEN")

POSTGRES_DB = os.getenv("POSTGRES_DB")
POSTGRES_USER = os.getenv("POSTGRES_USER")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD")
POSTGRES_HOST = os.getenv("POSTGRES_HOST")
POSTGRES_PORT = int(os.getenv("POSTGRES_PORT", 5432))

logging.getLogger("langchain").setLevel(logging.ERROR)
logging.getLogger("httpx").setLevel(logging.ERROR)
logging.getLogger("openai").setLevel(logging.ERROR)
logging.getLogger("httpcore").setLevel(logging.ERROR)
logging.getLogger("opentelemetry").setLevel(logging.ERROR)

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent
DOMAIN= os.getenv("DOMAIN")

WSGI_APPLICATION = 'chatbot.wsgi.application'
ASGI_APPLICATION = 'chatbot.asgi.application'

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = 'django-insecure-#)$bfczjpp3&)z36i99)lkuq-!*xk$f)trgy0vc!by5v$9ufgv'

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = False

ALLOWED_HOSTS = [
    h.strip() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()
]
# ALLOWED_HOSTS = [DOMAIN]
# Application definition

INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'django.contrib.admin',
    'django_crontab',
    'rest_framework.authtoken',
    "channels", # Websocket channel
    'aiflow.apps.AiflowConfig',
    'django_celery_beat'

]

# CRONJOBS = [
#     ('59 23 * * *', 'aiflow.crons.analysis.generate_analysis_for_sessions'),
#     ('59 23 * * *', 'aiflow.crons.daily_summary.daily_summary_job'),
#     ('59 23 * * *', 'aiflow.crons.deactive_idle.deactivate_sessions_cron'),
# ]

CSRF_TRUSTED_ORIGINS =[f"https://{DOMAIN}"]
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
]
import os

LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOG_DIR, "app.log")
APP_LOG_LEVEL = os.getenv("APP_LOG_LEVEL", "INFO").upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,

    "formatters": {
        "verbose": {
            "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        },
        "simple": {
            "format": "[%(levelname)s] %(name)s: %(message)s"
        },
    },
    "filters": {
        "drop_telemetry_noise": {
            "()": "chatbot.logging_filters.DropTelemetryNoiseFilter",
        },
    },

    "handlers": {
        "file": {
            "level": APP_LOG_LEVEL,
            "class": "logging.FileHandler",
            "filename": LOG_FILE,
            "formatter": "verbose",
            "encoding": "utf-8",
        },
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
        "null": {
            "class": "logging.NullHandler",
        },
        "azure": {
            "class": "opentelemetry.sdk._logs.LoggingHandler",
            "level": APP_LOG_LEVEL,
            "filters": ["drop_telemetry_noise"],
        },
    },

    "root": {
        "handlers": ["console", "azure", "file"],
        "level": APP_LOG_LEVEL,
    },

    "loggers": {
        "django": {
            "handlers": ["console", "azure"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["azure"],
            "level": "ERROR",
            "propagate": False,
        },
        "django.db.backends": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "azure.core.pipeline.policies.http_logging_policy": {
            "handlers": ["null"],
            "level": "CRITICAL",
            "propagate": False,
        },
        # K8s pod IPs hit the service via probes / proxies / port scans;
        # Django's default ERROR-level "Invalid HTTP_HOST header" log
        # fires Sentry alerts (CHAT-SERVICE-3). Drop the events here.
        "django.security.DisallowedHost": {
            "handlers": ["null"],
            "propagate": False,
        },
        # Azure Monitor batch exporter read-timeouts on the
        # applicationinsights endpoint are transient and self-recover;
        # don't forward to Sentry (CHAT-SERVICE-1).
        "azure.monitor.opentelemetry.exporter": {
            "handlers": ["console"],
            "level": "CRITICAL",
            "propagate": False,
        },
        "azure.core.pipeline.transport._requests_basic": {
            "handlers": ["console"],
            "level": "CRITICAL",
            "propagate": False,
        },
        "opentelemetry.context": {
            "handlers": ["null"],
            "level": "CRITICAL",
            "propagate": False,
        },
        "urllib3": {
            "handlers": ["console", "azure"],
            "level": "WARNING",
            "propagate": False,
        },
        "httpx": {
            "handlers": ["console", "azure"],
            "level": "WARNING",
            "propagate": False,
        },
        "httpcore": {
            "handlers": ["console", "azure"],
            "level": "WARNING",
            "propagate": False,
        },
        "openai": {
            "handlers": ["console", "azure"],
            "level": "WARNING",
            "propagate": False,
        },
        "websockets": {
            "handlers": ["console", "azure"],
            "level": "WARNING",
            "propagate": False,
        },
        "numba": {
            "handlers": ["console", "azure"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}



ROOT_URLCONF = 'chatbot.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'static'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'chatbot.wsgi.application'
import os

# psycopg_pool sizing — the chat-service pod runs ASGI uvicorn workers
# AND `manage.py crontab run` short-lived processes that share a single
# pool. Default psycopg pool max_size=4 starved the cron and produced
# PoolTimeout (Sentry CHAT-SERVICE-4). Make these tunable via env.
DB_POOL_MIN_SIZE = int(os.getenv("DB_POOL_MIN_SIZE", "2"))
DB_POOL_MAX_SIZE = int(os.getenv("DB_POOL_MAX_SIZE", "20"))
DB_POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "30"))
DB_POOL_MAX_LIFETIME = int(os.getenv("DB_POOL_MAX_LIFETIME", "1800"))
DB_POOL_MAX_IDLE = int(os.getenv("DB_POOL_MAX_IDLE", "600"))

# When OPTIONS["pool"] is set, Django ignores CONN_MAX_AGE and
# CONN_HEALTH_CHECKS (the pool manages connection lifecycle) — see
# https://docs.djangoproject.com/en/5.2/ref/databases/#connection-pool
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('POSTGRES_DB', 'database'),
        'USER': os.getenv('POSTGRES_USER', 'CHATBOT'),
        'PASSWORD': os.getenv('POSTGRES_PASSWORD', 'chatbot'),
        'HOST': os.getenv('POSTGRES_HOST', 'db'),
        'PORT': os.getenv('POSTGRES_PORT', '5434'),
        'OPTIONS': {
            'pool': {
                'min_size': DB_POOL_MIN_SIZE,
                'max_size': DB_POOL_MAX_SIZE,
                'timeout': DB_POOL_TIMEOUT,
                'max_lifetime': DB_POOL_MAX_LIFETIME,
                'max_idle': DB_POOL_MAX_IDLE,
            },
        },
    }
}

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

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'UTC'

USE_I18N = True

USE_TZ = True



STATIC_URL = '/static/'

STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.TokenAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ]
}


REDIS_URL = build_redis_url()
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [REDIS_URL],
            "capacity": int(os.getenv("CHANNEL_LAYER_CAPACITY", "1000")),
            "expiry": int(os.getenv("CHANNEL_LAYER_EXPIRY", "60")),
        },
    },
}

CELERY_BROKER_URL = REDIS_URL
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'

CELERY_TIMEZONE = 'UTC'

CELERY_BEAT_SCHEDULE = {
    # Measured data from profiling + backend, cached for session starts.
    'refresh-profile-snapshots': {
        'task': 'aiflow.tasks.profile_snapshot.refresh_recent_profile_snapshots',
        'schedule': crontab(hour=3, minute=17),
    },
    # Nightly daily analysis (source=daily) over all the day's sessions. Sessions
    # are also analysed at close (source=session) by generate_analysis_for_session.
    'generate-analysis-for-sessions': {
        'task': 'aiflow.tasks.analysis.generate_analysis_for_sessions',
        'schedule': crontab(hour=23, minute=59),
    },

    'daily-summary-job': {
        'task': 'aiflow.tasks.daily_summary.daily_summary_job',
        'schedule': crontab(hour=23, minute=59),
    },

    'deactivate-sessions-cron': {
        'task': 'aiflow.tasks.deactive_idle.deactivate_sessions_cron',
        'schedule': crontab(hour=23, minute=59),
    },
        'select-trait-focus-for-users': {
        'task': 'aiflow.tasks.trait_focus.select_trait_focus_for_users',
        'schedule': crontab(hour=23, minute=59),
    },
    'expire-smart-events-daily': {
    'task': 'aiflow.tasks.expired_event.expire_events',
    'schedule': crontab(hour=23, minute=59),
    },
}
# Sentry — DSN-gated, no-op when SENTRY_DSN is not set. Called at the
# bottom of settings so APP_VERSION / DEPLOY / OTEL_DEPLOYMENT_ENVIRONMENT
# are already resolved.
init_sentry()
