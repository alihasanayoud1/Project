"""ASGI config for chatbot project.

OpenTelemetry must be initialised before Django is imported so that
auto-instrumentation can patch Django, psycopg2, requests, etc.
"""
import os
import warnings

from chatbot.otel import init_telemetry

warnings.filterwarnings("ignore")

DEPLOY = os.getenv("DEPLOY")
if DEPLOY in ["prod", "stg"]:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.stg")
else:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "chatbot.local")

# Initialise OpenTelemetry BEFORE django.setup() so instrumentors can
# patch Django, psycopg2, requests, httpx, redis before first import.
init_telemetry()

import asyncio
import concurrent.futures
import django

django.setup()

# The default thread pool (min(32, cpu+4)) is too small for concurrent DB-heavy
# WebSocket inits. Match it to the DB pool max so threads are never the bottleneck.
import os as _os
_pool_size = int(_os.getenv("DB_POOL_MAX_SIZE", "20"))
asyncio.get_event_loop().set_default_executor(
    concurrent.futures.ThreadPoolExecutor(max_workers=_pool_size)
)

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from django.core.asgi import get_asgi_application

import aiflow.routing

application = ProtocolTypeRouter({
    "http": get_asgi_application(),
    "websocket": AuthMiddlewareStack(
        URLRouter(aiflow.routing.websocket_urlpatterns)
    ),
})
