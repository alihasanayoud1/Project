"""Patterns linked to taxonomy topics and tracked over time."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from aiflow.core.database.user_model import (
    apply_session_synthesis, backfill_pattern_topics, load_user_model, pattern_timeline,
    topic_fields, trend_text,
)
from aiflow.models import (
    History, SessionTopic, UserData, UserDataEvidence, UserDataSource, UserDataType, UserSession,
)
from aiflow.taxonomy import get_taxonomy
from aiflow.workflow.prompts.realtime.user_model import render_user_model

TOPIC = "work_goals_challenges"


class TopicFieldsTest(SimpleTestCase):
    def test_only_real_ids_are_kept(self):
        sub = get_taxonomy().subtopics_of(TOPIC)[0].id
        self.assertEqual(
            topic_fields({"topic_id": TOPIC, "subtopic_id": sub, "pattern_type": "avoidance_pattern"}),
            {"topic_id": TOPIC, "subtopic_id": sub, "pattern_type": "avoidance_pattern"},
        )
        self.assertEqual(topic_fields({"topic_id": "made_up", "pattern_type": "vibes"}), {})
        # a subtopic of another topic is dropped
        other = next(s.id for s in get_taxonomy().subtopics if s.parent_id != TOPIC)
        self.assertEqual(topic_fields({"topic_id": TOPIC, "subtopic_id": other}), {"topic_id": TOPIC})


class PatternTaxonomyTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="taxo-user", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="taxo-s1")
        self.turn = History.objects.create(user=self.user, session=self.session,
                                           user_text="I avoid telling my manager when I disagree.",
                                           assistant_text="…")
        self.turns = [{"id": self.turn.pk, "user_text": self.turn.user_text}]
        self.now = timezone.now()

    def _synth(self, **extra):
        item = {"key": "avoids_disagreeing", "statement": "Avoids disagreeing with the manager",
                "evidence": [{"turn_id": self.turn.pk, "quote": "I avoid telling my manager"}], **extra}
        apply_session_synthesis(self.user.id, {"observations": [item]}, session=self.session, turns=self.turns)
        return UserData.objects.get(data_type=UserDataType.OBSERVATION)

    def test_topic_is_stored_on_item_and_evidence(self):
        row = self._synth(topic_id=TOPIC, pattern_type="avoidance_pattern")
        self.assertEqual(row.value["topic_id"], TOPIC)
        self.assertEqual(row.value["pattern_type"], "avoidance_pattern")
        self.assertEqual(UserDataEvidence.objects.get().topic_id, TOPIC)

    def test_missing_topic_takes_the_sessions_primary_topic(self):
        row = self._synth()
        self.assertNotIn("topic_id", row.value)
        SessionTopic.objects.create(session=self.session, topic_id=TOPIC, grouping="professional",
                                    confidence=0.9, is_primary=True, taxonomy_version="1")
        backfill_pattern_topics(self.session)
        row.refresh_from_db()
        self.assertEqual(row.value["topic_id"], TOPIC)
        self.assertEqual(UserDataEvidence.objects.get().topic_id, TOPIC)

    def _evidence(self, row, days_ago, n=1):
        for i in range(n):
            session = UserSession.objects.create(user=self.user, session_key=f"t{days_ago}-{i}")
            ev = UserDataEvidence.objects.create(user_data=row, session=session, quote="q", topic_id=TOPIC)
            UserDataEvidence.objects.filter(pk=ev.pk).update(created_at=self.now - timedelta(days=days_ago))

    def _row(self):
        return UserData.objects.create(user=self.user, data_type=UserDataType.OBSERVATION, key="p",
                                       value={"statement": "freezes when judged"},
                                       source=UserDataSource.SESSION_SYNTHESIS, evidence_status="supported")

    def test_rising_and_fading_and_new(self):
        rising, fading, new = self._row(), None, None
        self._evidence(rising, 40, 1); self._evidence(rising, 5, 3)
        fading = UserData.objects.create(user=self.user, data_type=UserDataType.OBSERVATION, key="f",
                                         value={"statement": "f"}, source=UserDataSource.SESSION_SYNTHESIS)
        self._evidence(fading, 40, 3)
        new = UserData.objects.create(user=self.user, data_type=UserDataType.OBSERVATION, key="n",
                                      value={"statement": "n"}, source=UserDataSource.SESSION_SYNTHESIS)
        self._evidence(new, 3, 2)
        t = pattern_timeline({rising.pk, fading.pk, new.pk}, self.now)
        self.assertEqual((t[rising.pk]["trend"], t[fading.pk]["trend"], t[new.pk]["trend"]),
                         ("rising", "fading", "new"))
        self.assertIn("more often in the last 4 weeks", trend_text(t[rising.pk]))
        self.assertIn("mostly about", trend_text(t[rising.pk]))
        self.assertEqual(trend_text(t[new.pk]), "")

    def test_only_a_changed_pattern_gets_an_over_time_line(self):
        rising = self._row()
        self._evidence(rising, 40, 1); self._evidence(rising, 5, 3)
        text = render_user_model(load_user_model(self.user.id, now=self.now))
        self.assertIn("over time: seen in 4 sessions since", text)
