"""Last session mood: sheet labels, the 60% rule, and storage."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from aiflow.models import UserSession
from aiflow.workflow.last_session_mood import (
    analyze,
    normalise,
    save,
)

MESSAGES = [
    {"user_text": "SYNTHETIC-OPENING", "assistant_text": "SYNTHETIC-REPLY"},
    {"user_text": "the morning felt heavy", "assistant_text": "say more about the morning"},
    {"user_text": "it feels lighter now", "assistant_text": "glad that landed"},
]

KEYS = (
    "start_mood_context",
    "start_mood_confidence",
    "start_mood_evidence_source_quote",
    "end_mood_context",
    "end_mood_confidence",
    "end_mood_evidence_source_quote",
)


def _payload(
    end_label="Positive",
    end_confidence=0.91,
    end_quote="it feels lighter now",
    start_label="Negative/distressed",
    start_confidence=0.8,
    start_quote="the morning felt heavy",
):
    return {
        "start_mood_context": start_label,
        "start_mood_confidence": start_confidence,
        "start_mood_evidence_source_quote": start_quote,
        "end_mood_context": end_label,
        "end_mood_confidence": end_confidence,
        "end_mood_evidence_source_quote": end_quote,
    }


def _reply(payload):
    message = SimpleNamespace(content=json.dumps(payload))
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _run_analyze(payload, model):
    client = MagicMock()
    client.chat.completions.create.return_value = _reply(payload)
    with patch("aiflow.workflow.last_session_mood._client", return_value=client):
        result = analyze(MESSAGES, model=model)
    return result, client


class MoodRuleTest(SimpleTestCase):
    def test_below_threshold_stores_unclear_and_keeps_quote_and_confidence(self):
        result = normalise(_payload(
            end_label="Positive",
            end_confidence=0.59,
            end_quote="lighter now",
            start_label="Negative/distressed",
            start_confidence=0.4,
            start_quote="rough morning",
        ))
        self.assertEqual(result["start_mood_context"], "Unclear")
        self.assertEqual(result["start_mood_confidence"], 0.4)
        self.assertEqual(result["start_mood_evidence_source_quote"], "rough morning")
        self.assertEqual(result["end_mood_context"], "Unclear")
        self.assertEqual(result["end_mood_confidence"], 0.59)
        self.assertEqual(result["end_mood_evidence_source_quote"], "lighter now")

    def test_threshold_keeps_the_label(self):
        result = normalise(_payload(
            end_label="Mixed",
            end_confidence=0.6,
            end_quote="up and down",
            start_label="Neutral",
            start_confidence=0.6,
            start_quote="steady",
        ))
        self.assertEqual(result["start_mood_context"], "Neutral")
        self.assertEqual(result["start_mood_confidence"], 0.6)
        self.assertEqual(result["start_mood_evidence_source_quote"], "steady")
        self.assertEqual(result["end_mood_context"], "Mixed")
        self.assertEqual(result["end_mood_confidence"], 0.6)
        self.assertEqual(result["end_mood_evidence_source_quote"], "up and down")

    def test_unknown_label_becomes_unclear(self):
        result = normalise(_payload(
            end_label="Happy",
            end_confidence=0.92,
            end_quote="a bright line",
            start_label="Positive",
            start_confidence=0.7,
            start_quote="a calm start",
        ))
        self.assertEqual(result["end_mood_context"], "Unclear")
        self.assertEqual(result["end_mood_confidence"], 0.92)
        self.assertEqual(result["end_mood_evidence_source_quote"], "a bright line")
        self.assertEqual(result["start_mood_context"], "Positive")

    def test_non_numeric_confidence_is_zero_and_values_above_one_clamp(self):
        high = normalise(_payload(
            end_label="Positive",
            end_confidence=2,
            end_quote="lighter now",
            start_label="Positive",
            start_confidence="high",
            start_quote="kept",
        ))
        self.assertEqual(high["start_mood_confidence"], 0)
        self.assertEqual(high["start_mood_context"], "Unclear")
        self.assertEqual(high["start_mood_evidence_source_quote"], "kept")
        self.assertEqual(high["end_mood_confidence"], 1)
        self.assertEqual(high["end_mood_context"], "Positive")

        flagged = normalise(_payload(end_label="Positive", end_confidence=True, end_quote="kept"))
        self.assertEqual(flagged["end_mood_confidence"], 0)
        self.assertEqual(flagged["end_mood_context"], "Unclear")
        self.assertEqual(flagged["end_mood_evidence_source_quote"], "kept")

        missing = normalise(_payload(end_label="Positive", end_confidence=None, end_quote="kept"))
        self.assertEqual(missing["end_mood_confidence"], 0)
        self.assertEqual(missing["end_mood_context"], "Unclear")

        low = normalise(_payload(end_label="Positive", end_confidence=-0.2, end_quote="kept"))
        self.assertEqual(low["end_mood_confidence"], 0)
        self.assertEqual(low["end_mood_context"], "Unclear")

    def test_call_does_not_send_temperature(self):
        result, client = _run_analyze(_payload(end_confidence=0.6, end_label="Neutral"), "gpt-4.1")
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "gpt-4.1")
        self.assertNotIn("temperature", kwargs)
        self.assertEqual(result["end_mood_context"], "Neutral")
        self._assert_call_shape(kwargs)

    def test_opening_turn_is_dropped_and_failure_returns_nothing(self):
        client = MagicMock()
        client.chat.completions.create.side_effect = RuntimeError("down")
        with patch("aiflow.workflow.last_session_mood._client", return_value=client):
            with self.assertLogs("aiflow.workflow.last_session_mood", level="ERROR"):
                failed = analyze(MESSAGES, model="gpt-4.1")
        self.assertIsNone(failed)

        client.chat.completions.create.side_effect = None
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))]
        )
        with patch("aiflow.workflow.last_session_mood._client", return_value=client):
            with self.assertLogs("aiflow.workflow.last_session_mood", level="ERROR"):
                broken = analyze(MESSAGES, model="gpt-4.1")
        self.assertIsNone(broken)

        with patch("aiflow.workflow.last_session_mood._client", return_value=client):
            opening_only = analyze(MESSAGES[:1], model="gpt-4.1")
        self.assertIsNone(opening_only)
        # The failed calls above are the only create() calls; an opening-only
        # transcript never reaches the model.
        self.assertEqual(client.chat.completions.create.call_count, 2)

    def _assert_call_shape(self, kwargs):
        self.assertEqual(
            kwargs["response_format"]["json_schema"]["schema"]["required"],
            list(KEYS),
        )
        system = kwargs["messages"][0]["content"]
        self.assertFalse(any(line.startswith(" ") for line in system.splitlines() if line))
        body = kwargs["messages"][1]["content"]
        self.assertNotIn("SYNTHETIC-OPENING", body)
        self.assertNotIn("SYNTHETIC-REPLY", body)
        self.assertIn("the morning felt heavy", body)
        self.assertIn("it feels lighter now", body)


class SessionMoodDatabaseTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="mood-user", password="x")

    def _session(self, key, mood=None):
        return UserSession.objects.create(
            user=self.user,
            session_key=key,
            last_session_mood=mood if mood is not None else {},
        )

    def test_field_help_text(self):
        help_text = UserSession._meta.get_field("last_session_mood").help_text
        self.assertIn("start_mood_context", help_text)
        self.assertIn("end_mood_context", help_text)
        self.assertIn("start_mood_evidence_source_quote", help_text)
        self.assertIn("end_mood_evidence_source_quote", help_text)
        self.assertTrue(UserSession._meta.get_field("last_session_mood").null)
        self.assertTrue(UserSession._meta.get_field("last_session_mood").blank)

    def test_low_confidence_save_keeps_quote_and_confidence(self):
        session = self._session("low")
        payload = _payload(
            end_label="Positive",
            end_confidence=0.59,
            end_quote="lighter now",
            start_label="Negative/distressed",
            start_confidence=0.4,
            start_quote="rough morning",
        )
        client = MagicMock()
        client.chat.completions.create.return_value = _reply(payload)
        with patch("aiflow.workflow.last_session_mood._client", return_value=client):
            saved = save(session, MESSAGES, model="gpt-4.1")
        session.refresh_from_db()
        self.assertEqual(saved["end_mood_context"], "Unclear")
        self.assertEqual(session.last_session_mood["start_mood_context"], "Unclear")
        self.assertEqual(session.last_session_mood["start_mood_confidence"], 0.4)
        self.assertEqual(session.last_session_mood["start_mood_evidence_source_quote"], "rough morning")
        self.assertEqual(session.last_session_mood["end_mood_context"], "Unclear")
        self.assertEqual(session.last_session_mood["end_mood_confidence"], 0.59)
        self.assertEqual(session.last_session_mood["end_mood_evidence_source_quote"], "lighter now")

    def test_save_writes_the_four_labels_on_the_closed_session(self):
        prior = self._session("prior")
        client = MagicMock()
        client.chat.completions.create.return_value = _reply(
            _payload(end_label="Positive", end_confidence=0.91, end_quote="lighter now")
        )
        with patch("aiflow.workflow.last_session_mood._client", return_value=client):
            saved = save(prior, MESSAGES, model="gpt-4.1")
        prior.refresh_from_db()
        self.assertEqual(saved["end_mood_context"], "Positive")
        self.assertEqual(prior.last_session_mood["end_mood_context"], "Positive")
        self.assertEqual(prior.last_session_mood["end_mood_confidence"], 0.91)
        self.assertEqual(prior.last_session_mood["end_mood_evidence_source_quote"], "lighter now")

    def test_save_skips_when_ending_mood_is_already_stored(self):
        session = self._session(
            "done",
            mood=_payload(end_label="Mixed", end_confidence=0.7, end_quote="both"),
        )
        client = MagicMock()
        with patch("aiflow.workflow.last_session_mood._client", return_value=client):
            result = save(session, MESSAGES, model="gpt-4.1")
        client.chat.completions.create.assert_not_called()
        self.assertIsNone(result)
        session.refresh_from_db()
        self.assertEqual(session.last_session_mood["end_mood_context"], "Mixed")

    def test_model_failure_leaves_the_session_unchanged(self):
        session = self._session("open")
        client = MagicMock()
        client.chat.completions.create.side_effect = RuntimeError("down")
        with patch("aiflow.workflow.last_session_mood._client", return_value=client):
            with self.assertLogs("aiflow.workflow.last_session_mood", level="ERROR"):
                result = save(session, MESSAGES, model="gpt-4.1")
        self.assertIsNone(result)
        session.refresh_from_db()
        self.assertEqual(session.last_session_mood or {}, {})
