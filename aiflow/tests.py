import contextvars
import logging

from django.conf import settings
from django.test import SimpleTestCase

from chatbot.sentry_setup import _IGNORED_LOGGERS


class OtelContextDetachIgnoredTest(SimpleTestCase):
    """Regression test for CHAT-SERVICE-D.

    When Django's ASGI handler dispatches a sync view to ThreadPoolExecutor
    it uses copy_context().run(), which creates a copy of the current
    contextvars.Context.  Any ContextVar token created in the parent context
    cannot be reset inside the copy — Python raises ValueError.

    OpenTelemetry catches this and logs "Failed to detach context" at ERROR
    level from the ``opentelemetry.context`` logger.  Sentry's
    LoggingIntegration would forward that ERROR to Sentry as a new issue
    unless the logger is explicitly suppressed.

    These tests verify the three-layer suppression that was added:

      1. ``opentelemetry.context`` is in ``_IGNORED_LOGGERS`` (Sentry-level).
      2. The Django LOGGING config routes it to a null handler at CRITICAL level
         (prevents Azure Monitor / Sentry from seeing it).
      3. The cross-context ValueError is reproducible (documents the root cause).
    """

    def test_ignored_loggers_contains_opentelemetry_context(self):
        self.assertIn(
            "opentelemetry.context",
            _IGNORED_LOGGERS,
            "opentelemetry.context must be in _IGNORED_LOGGERS to suppress "
            "CHAT-SERVICE-D noise from reaching Sentry",
        )

    def test_logging_config_silences_opentelemetry_context(self):
        loggers = settings.LOGGING.get("loggers", {})
        self.assertIn(
            "opentelemetry.context",
            loggers,
            "LOGGING must declare opentelemetry.context to prevent it "
            "reaching the azure/Sentry handler",
        )
        cfg = loggers["opentelemetry.context"]
        self.assertFalse(
            cfg.get("propagate", True),
            "opentelemetry.context logger must not propagate to root handler",
        )
        self.assertEqual(
            cfg.get("level"),
            "CRITICAL",
            "opentelemetry.context logger level must be CRITICAL so no "
            "ERROR records pass through",
        )
        self.assertEqual(
            cfg.get("handlers"),
            ["null"],
            "opentelemetry.context must route only to the null handler — "
            "adding azure/console here would forward OTel noise to Azure Monitor",
        )

    def test_cross_context_token_reset_raises_value_error(self):
        """Document that the root-cause exception is reproducible."""
        cv = contextvars.ContextVar("test_var", default=None)
        token = cv.set("value_set_in_parent")

        error_raised = None

        def run_in_copy():
            nonlocal error_raised
            try:
                cv.reset(token)
            except ValueError as exc:
                error_raised = exc

        contextvars.copy_context().run(run_in_copy)
        self.assertIsInstance(
            error_raised,
            ValueError,
            "reset() of a token from the parent context must raise ValueError "
            "inside a copy_context().run() — this is the root cause of CHAT-SERVICE-D",
        )

    def test_opentelemetry_context_logger_effective_level_and_propagation(self):
        """opentelemetry.context logger must be CRITICAL + non-propagating at runtime."""
        otel_logger = logging.getLogger("opentelemetry.context")
        # propagate=False is set in LOGGING, so the root handler never sees these records.
        self.assertFalse(
            otel_logger.propagate,
            "opentelemetry.context must not propagate — otherwise root handler "
            "(which includes Sentry/Azure) would receive OTel detach errors",
        )
        # Effective level must be CRITICAL (50) so ERROR (40) records are filtered.
        self.assertEqual(
            otel_logger.level,
            logging.CRITICAL,
            "opentelemetry.context logger level must be CRITICAL so that ERROR "
            "records from 'Failed to detach context' are filtered out",
        )
