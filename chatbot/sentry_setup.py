"""
Sentry initialization for the chatbot project.

Mirrors the pattern used in emotion-recognition/backend/backend/settings.py:
- DSN-gated: no-op when ``SENTRY_DSN`` is not set (so local dev is silent).
- ``send_default_pii`` is disabled by default and can be explicitly enabled
  with ``SENTRY_SEND_DEFAULT_PII=true``. An ``EventScrubber`` denylist is
  extended for chat-specific secrets (OpenAI / Azure / HuggingFace tokens
  that may surface in request bodies, frame locals or breadcrumbs).
- Default integrations enabled — sentry-sdk auto-detects Django, Redis,
  HTTPX, OpenAI, langchain, etc. The chat service has no Celery, so the
  worker/web split from the backend is not needed here.

Sentry-sdk 2.x and the Azure Monitor OpenTelemetry distro coexist: Sentry
runs its own scope/transaction model and exports to Sentry; Azure Monitor
exports OTel spans to Application Insights. They do not share span state
unless explicitly wired.

Call ``init_sentry()`` from each Django settings file's bottom — settings
loads once per process, after env vars are resolved, before requests run.
"""
import os

import sentry_sdk
from sentry_sdk.integrations.logging import ignore_logger
from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber

# DEFAULT_DENYLIST already covers password / token / secret / authorization
# / cookie / api_key. The additions below catch chat-specific field names
# that appear in our request bodies, OpenAI/Azure SDK frame locals and
# langchain breadcrumbs and would otherwise leak into Sentry events.
_CHAT_SCRUB_DENYLIST = DEFAULT_DENYLIST + [
    "openai_api_key",
    "openai_key",
    "azure_openai_key",
    "azure_openai_api_key",
    "azure_endpoint",  # contains api-key in query string
    "azure_storage_connection_string",
    "hf_token",
    "huggingface_token",
    "evaluate_token",
    "x-api-key",
    "x_api_key",
]

DEFAULT_TRACES_SAMPLE_RATE = 0.1
DEFAULT_PROFILES_SAMPLE_RATE = 0.1

# Loggers we never want to forward to Sentry. Their events are either
# infra-driven noise (DisallowedHost from K8s probes / port scans —
# Sentry CHAT-SERVICE-3), transient telemetry-export failures that
# auto-recover (Azure Monitor exporter read timeouts —
# Sentry CHAT-SERVICE-1), or known OTel/Django-ASGI threading
# artefacts (CHAT-SERVICE-D). All are captured at ERROR level and
# would otherwise burn through Sentry quota without representing
# real application failures.
_IGNORED_LOGGERS = (
    "django.security.DisallowedHost",
    "azure.monitor.opentelemetry.exporter",
    "azure.monitor.opentelemetry.exporter.export._base",
    "azure.core.pipeline.transport._requests_basic",
    "opentelemetry.context",
)


def _sample_rate(env_var: str, default: float) -> float:
    """Read a 0..1 sample-rate env var; fall back to ``default`` on parse error."""
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value < 0.0:
        return 0.0
    if value > 1.0:
        return 1.0
    return value


def init_sentry() -> None:
    """Initialise Sentry if ``SENTRY_DSN`` is set; no-op otherwise.

    Idempotent: sentry_sdk.init can be called multiple times — the last
    call wins. Safe to invoke from each settings file even if Django is
    re-imported in tests.
    """
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return

    for logger_name in _IGNORED_LOGGERS:
        ignore_logger(logger_name)

    send_default_pii = os.environ.get("SENTRY_SEND_DEFAULT_PII", "false").lower() in (
        "true",
        "1",
        "yes",
    )

    sentry_sdk.init(
        dsn=dsn,
        environment=os.environ.get(
            "OTEL_DEPLOYMENT_ENVIRONMENT",
            os.environ.get("DEPLOY", "unknown"),
        ),
        release=os.environ.get("APP_VERSION", "0.0.0"),
        send_default_pii=send_default_pii,
        traces_sample_rate=_sample_rate(
            "SENTRY_TRACES_SAMPLE_RATE", DEFAULT_TRACES_SAMPLE_RATE
        ),
        profiles_sample_rate=_sample_rate(
            "SENTRY_PROFILES_SAMPLE_RATE", DEFAULT_PROFILES_SAMPLE_RATE
        ),
        event_scrubber=EventScrubber(
            denylist=_CHAT_SCRUB_DENYLIST,
            recursive=True,
        ),
    )
