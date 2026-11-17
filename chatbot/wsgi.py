"""WSGI config for chatbot project.

OpenTelemetry must be initialised before Django is imported so that
auto-instrumentation can patch Django, psycopg2, requests, etc.
"""
import os
import warnings

from dotenv import load_dotenv

from chatbot.otel import init_telemetry

warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=ResourceWarning)
warnings.filterwarnings("ignore")

load_dotenv(".env")

DEPLOY = os.getenv("DEPLOY")
if DEPLOY in ["dev", "stg"]:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.stg")
else:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.local")

# Initialise OpenTelemetry BEFORE Django is imported so instrumentors can
# patch Django, psycopg2, requests, httpx, redis before first import.
init_telemetry()

from django.core.wsgi import get_wsgi_application
from whitenoise import WhiteNoise

application = get_wsgi_application()

if DEPLOY in ["dev", "stg"]:
    application = WhiteNoise(application, root="/staticfiles")
