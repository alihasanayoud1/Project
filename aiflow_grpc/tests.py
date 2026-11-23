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


class OpeningDecisionTest(SimpleTestCase):
    """Continuity scoring for the session opening (Conversation Orchestration §8)."""

    def setUp(self):
        from datetime import datetime, timedelta, timezone as dt_timezone

        self.now = datetime(2026, 10, 24, 9, 0, tzinfo=dt_timezone.utc)
        self.days = lambda n: timedelta(days=n)

    def candidate(self, **kwargs):
        from aiflow.core.managers.continuity import Candidate

        defaults = {"key": "k", "kind": "event", "text": "job interview", "status": "confirmed",
                    "salience": 0.8, "goal_relevance": 0.8}
        return Candidate(**(defaults | kwargs))

    def test_event_that_just_happened_opens_with_follow_up(self):
        from aiflow.core.managers.continuity import decide_opening

        event = self.candidate(due_at=self.now - self.days(1), created_at=self.now - self.days(3))
        decision = decide_opening([event], self.now)
        self.assertEqual(decision.strategy, "continuity")
        self.assertIs(decision.thread, event)

    def test_no_candidates_opens_neutrally(self):
        from aiflow.core.managers.continuity import decide_opening

        self.assertEqual(decide_opening([], self.now).strategy, "neutral")

    def test_rejected_item_never_ranks(self):
        from aiflow.core.managers.continuity import decide_opening

        event = self.candidate(status="rejected", due_at=self.now - self.days(1))
        decision = decide_opening([event], self.now)
        self.assertEqual(decision.ranked, [])
        self.assertEqual(decision.strategy, "neutral")

    def test_commitment_from_last_night_is_not_followed_up_yet(self):
        from datetime import timedelta
        from aiflow.core.managers.continuity import decide_opening

        commitment = self.candidate(kind="commitment", text="talk to my sister",
                                    created_at=self.now - timedelta(hours=10))
        self.assertNotEqual(decide_opening([commitment], self.now).strategy, "continuity")

    def test_sensitive_thread_is_context_only(self):
        from aiflow.core.managers.continuity import decide_opening

        grief = self.candidate(kind="unresolved", text="loss of father", sensitive=True,
                               salience=1.0, goal_relevance=1.0, created_at=self.now - self.days(2))
        decision = decide_opening([grief], self.now)
        self.assertEqual(decision.strategy, "context_available")
        self.assertEqual(decision.gate_reason, "sensitive")

    def test_goal_alone_does_not_open_the_conversation(self):
        from aiflow.core.managers.continuity import decide_opening

        goal = self.candidate(kind="goal", text="become less reactive", goal_relevance=1.0,
                              created_at=self.now - self.days(5))
        self.assertNotEqual(decide_opening([goal], self.now).strategy, "continuity")

    def test_old_event_decays_out(self):
        from aiflow.core.managers.continuity import decide_opening

        event = self.candidate(due_at=self.now - self.days(40))
        self.assertEqual(decide_opening([event], self.now).ranked, [])


class UserModelPromptTest(SimpleTestCase):
    def test_provisional_items_are_labelled(self):
        from aiflow.workflow.prompts.realtime.user_model import render_user_model

        text = render_user_model({
            "validated": [],
            "provisional": [{"item_id": 7, "type": "hypothesis", "text": "delays evaluated work",
                             "status": "hypothesis"}],
            "open_loops": [], "rejected": [], "unknown": [],
        })
        self.assertIn("PROVISIONAL", text)
        self.assertIn("[item_id 7] hypothesis: delays evaluated work (working hypothesis)", text)

    def test_empty_model_renders_nothing(self):
        from aiflow.workflow.prompts.realtime.user_model import render_user_model

        self.assertEqual(render_user_model({"validated": [], "provisional": []}), "")

    def test_neutral_opening_without_thread(self):
        from aiflow.workflow.prompts.realtime.user_model import render_opening_decision

        self.assertIn("NEUTRAL OPENING", render_opening_decision({"strategy": "continuity", "thread": None}))
