"""Phase 1 against a real Postgres + Django test database."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from aiflow.core.database.sessions import close_session_db
from aiflow.core.database.topics import (
    get_recent_topic_memory_sync,
    save_session_topics_sync,
)
from aiflow.models import SessionTopic, UserSession
from aiflow.taxonomy import get_taxonomy, validate
from aiflow.text_limits import SESSION_SUMMARY_MAX_LENGTH
from aiflow.taxonomy.topic_memory import format_topic_pattern_lines, TOPIC_MEMORY_DAYS, TOPIC_PATTERN_LIMIT


class Phase1DatabaseTest(TestCase):
    def setUp(self):
        get_taxonomy.cache_clear()
        self.user = User.objects.create_user(username="phase1-user", password="x")
        self.taxonomy = get_taxonomy()

    def _session(self, key, created_at=None):
        session = UserSession.objects.create(
            user=self.user,
            session_key=key,
        )
        if created_at is not None:
            UserSession.objects.filter(pk=session.pk).update(created_at=created_at)
            session.refresh_from_db()
        return session

    def _classification(self, topic_id, feeling, outcome_note):
        return validate(
            {
                "topics": [
                    {
                        "id": topic_id,
                        "confidence": 0.92,
                        "primary": True,
                        "feeling": feeling,
                        "outcome_note": outcome_note,
                    }
                ]
            },
            self.taxonomy,
        )

    def test_schema_has_phase1_columns_and_summary_cap(self):
        summary_field = UserSession._meta.get_field("session_summary")
        self.assertEqual(summary_field.max_length, SESSION_SUMMARY_MAX_LENGTH)
        feeling_field = SessionTopic._meta.get_field("feeling")
        self.assertEqual(
            set(c[0] for c in feeling_field.choices),
            {"positive", "negative", "neutral", "mixed"},
        )
        self.assertTrue(SessionTopic._meta.get_field("outcome_note"))

    def test_save_and_reload_topic_feeling_and_outcome(self):
        session = self._session("sess-work")
        classification = self._classification(
            "work_goals_challenges",
            "negative",
            "decided to raise it with their manager",
        )
        self.assertTrue(save_session_topics_sync(session.session_key, classification))

        row = SessionTopic.objects.get(
            session=session, topic_id="work_goals_challenges", subtopic_id=""
        )
        self.assertEqual(row.feeling, "negative")
        self.assertEqual(row.outcome_note, "decided to raise it with their manager")

    def test_recent_topic_memory_aggregates_ninety_days(self):
        older = timezone.now() - timedelta(days=10)
        newer = timezone.now() - timedelta(days=2)
        first = self._session("sess-health-1", created_at=older)
        second = self._session("sess-health-2", created_at=newer)
        current = self._session("sess-current")

        save_session_topics_sync(
            first.session_key,
            self._classification("health", "positive", "morning runs finally stuck"),
        )
        SessionTopic.objects.filter(session=first).update(created_at=older)
        save_session_topics_sync(
            second.session_key,
            self._classification("health", "negative", "travel knocked it off"),
        )
        SessionTopic.objects.filter(session=second).update(created_at=newer)

        patterns = get_recent_topic_memory_sync(
            self.user.id,
            current_session_key=current.session_key,
            days=TOPIC_MEMORY_DAYS,
            limit=TOPIC_PATTERN_LIMIT,
        )
        self.assertEqual(len(patterns), 1)
        self.assertEqual(patterns[0]["topic_id"], "health")
        self.assertEqual(patterns[0]["count"], 2)
        self.assertEqual(patterns[0]["last_outcome"], "travel knocked it off")
        line = format_topic_pattern_lines(patterns)[0]
        self.assertIn("Health", line)
        self.assertIn("a few times", line)
        self.assertIn("travel knocked it off", line)

    def test_old_topic_rows_outside_ninety_days_are_ignored(self):
        stale = timezone.now() - timedelta(days=100)
        session = self._session("sess-stale", created_at=stale)
        current = self._session("sess-now")
        save_session_topics_sync(
            session.session_key,
            self._classification("health", "positive", "should not appear"),
        )
        SessionTopic.objects.filter(session=session).update(created_at=stale)

        patterns = get_recent_topic_memory_sync(
            self.user.id,
            current_session_key=current.session_key,
            days=TOPIC_MEMORY_DAYS,
        )
        self.assertEqual(patterns, [])

    def test_close_session_clips_summary_and_still_saves_status(self):
        session = self._session("sess-close")
        too_long = "x" * (SESSION_SUMMARY_MAX_LENGTH + 80)
        close_session_db.func(session.session_key, too_long, None)
        session.refresh_from_db()
        self.assertEqual(len(session.session_summary), SESSION_SUMMARY_MAX_LENGTH)
        self.assertEqual(session.status, "disactive")
        self.assertIsNotNone(session.duration)
