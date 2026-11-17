"""
OpenTelemetry initialization for the chatbot project.

Wires the service into Azure Application Insights via the
``azure-monitor-opentelemetry`` distro. The distro configures the
TracerProvider, MeterProvider and LoggerProvider, plus automatic
instrumentations for Django, psycopg2, requests, urllib and urllib3.
Redis and HTTPX are not bundled in the distro, so they are activated
explicitly here.

Sampling is controlled via the standard Microsoft OTel env vars:

    OTEL_TRACES_SAMPLER=microsoft.fixed_percentage
    OTEL_TRACES_SAMPLER_ARG=0.1

Env-var samplers take precedence over any in-code sampler the distro
would configure, so sampling is not passed as a kwarg here. See
https://learn.microsoft.com/azure/azure-monitor/app/opentelemetry-configuration

All behaviour is driven by environment variables so instrumentation is a
no-op in local dev when ``OTEL_ENABLED`` is not set (or when the legacy
``ENABLE_TELEMETRY`` flag is explicitly ``false``).

Usage
-----
Call ``init_telemetry()`` **once**, before Django is fully loaded — i.e.
from ``wsgi.py`` / ``asgi.py`` / ``manage.py``.
"""
import logging
import os
import threading

from azure.monitor.opentelemetry import configure_azure_monitor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.sdk.resources import Resource

logger = logging.getLogger(__name__)

_INITIALISED = False
_INIT_LOCK = threading.Lock()

DEFAULT_SERVICE_NAME = "chat-service"
AZURE_CONNECTION_STRING_ENV = "APPLICATIONINSIGHTS_CONNECTION_STRING"
LEGACY_ENABLE_FLAG = "ENABLE_TELEMETRY"
PRIMARY_ENABLE_FLAG = "OTEL_ENABLED"
TRUTHY = ("true", "1", "yes")


def _is_enabled() -> bool:
    """Return True when telemetry should be active.

    Backwards-compatible with the legacy ``ENABLE_TELEMETRY`` flag — if
    either ``OTEL_ENABLED`` or ``ENABLE_TELEMETRY`` is truthy the service
    starts emitting telemetry. ``ENABLE_TELEMETRY=false`` explicitly
    disables it (matches the previous local-eng behaviour).
    """
    legacy = os.environ.get(LEGACY_ENABLE_FLAG, "").lower()
    if legacy and legacy not in TRUTHY:
        return False
    primary = os.environ.get(PRIMARY_ENABLE_FLAG, "").lower()
    if primary in TRUTHY:
        return True
    return legacy in TRUTHY


def _build_resource() -> Resource:
    """Build the OTel Resource describing this service."""
    return Resource.create(
        {
            "service.name": os.environ.get("OTEL_SERVICE_NAME", DEFAULT_SERVICE_NAME),
            "service.version": os.environ.get("APP_VERSION", "0.0.0"),
            "deployment.environment": os.environ.get(
                "OTEL_DEPLOYMENT_ENVIRONMENT", os.environ.get("DEPLOY", "development")
            ),
        }
    )


def _extra_instrumentations() -> None:
    """Activate instrumentations not bundled in the Azure Monitor distro.

    Security: Redis / HTTPX payloads and SQL parameters are not captured
    by default. Do not enable payload capture without a redaction hook —
    command args may contain tokens, OTPs, or PII.
    """
    RedisInstrumentor().instrument()
    HTTPXClientInstrumentor().instrument()
    # set_logging_format=False: Django's dictConfig would overwrite
    # basicConfig anyway; we only need the record-factory that injects
    # otelTraceID / otelSpanID / otelServiceName fields onto records.
    LoggingInstrumentor().instrument(set_logging_format=False)


def _post_fork_reinit() -> None:
    """Reset init flag after fork so child workers re-initialise OTel.

    Background threads used by the Azure Monitor exporter and batch span
    processor do not survive fork(). Without this, child processes would
    silently stop emitting telemetry.
    """
    global _INITIALISED
    _INITIALISED = False


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_post_fork_reinit)


def init_telemetry() -> None:
    """
    One-shot initialisation of OpenTelemetry against Azure Application Insights.

    Safe to call multiple times — only the first call per process has effect.
    Thread-safe via ``_INIT_LOCK``.
    """
    global _INITIALISED

    if _INITIALISED:
        return

    with _INIT_LOCK:
        if _INITIALISED:
            return

        if not _is_enabled():
            logger.debug("OpenTelemetry is disabled (OTEL_ENABLED is not set).")
            _INITIALISED = True
            return

        connection_string = os.environ.get(AZURE_CONNECTION_STRING_ENV, "").strip()
        if not connection_string:
            logger.warning(
                "OTEL_ENABLED is set but %s is empty — skipping telemetry init.",
                AZURE_CONNECTION_STRING_ENV,
            )
            _INITIALISED = True
            return

        try:
            configure_azure_monitor(
                connection_string=connection_string,
                resource=_build_resource(),
            )
            _extra_instrumentations()
        except Exception:
            logger.exception(
                "Failed to initialise Azure Monitor OpenTelemetry — continuing without telemetry."
            )
            _INITIALISED = True
            return

        _INITIALISED = True
        logger.info(
            "OpenTelemetry initialised for Azure Monitor — service=%s sampler=%s arg=%s",
            os.environ.get("OTEL_SERVICE_NAME", DEFAULT_SERVICE_NAME),
            os.environ.get("OTEL_TRACES_SAMPLER", "<distro-default>"),
            os.environ.get("OTEL_TRACES_SAMPLER_ARG", ""),
        )
