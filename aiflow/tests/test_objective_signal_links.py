"""Objective-signal links: measured data linked to what the user said."""

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from aiflow.core.database.objective_signals import objective_summary
from aiflow.core.database.user_model import apply_session_synthesis, load_user_model
from aiflow.models import (
    EvidenceStatus, History, Log, UserData, UserDataType, UserModelLayer, UserSession,
)
from aiflow.workflow.prompts.realtime.user_model import render_user_model

TURN = "I just can't focus at work these days."


class ObjectiveSummaryTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="objective-user", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="obj-s1")

    def test_summary_without_data_is_safe(self):
        text = objective_summary(self.user.id, self.session)
        self.assertIn("Games played in the last 14 days: none.", text)
        self.assertIn("Other KAION sessions in the last 14 days: none.", text)

    def test_games_and_usage_are_counted(self):
        UserSession.objects.create(user=self.user, session_key="obj-s0")
        Log.objects.create(session=self.session, log_type="Game", name="submit_game",
                           value={"game_name": "Mahjong"})
        text = objective_summary(self.user.id, self.session)
        self.assertIn("Games played in the last 14 days: 1 (Mahjong).", text)
        self.assertIn("Other KAION sessions in the last 14 days: 1", text)


class ObjectiveLinksTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="link-user", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="link-s1")
        self.turn = History.objects.create(user=self.user, session=self.session,
                                           user_text=TURN, assistant_text="…")

    def _apply(self, link):
        return apply_session_synthesis(
            self.user.id, {"objective_signal_links": [link]}, session=self.session,
            turns=[{"id": self.turn.pk, "user_text": TURN}],
        )

    def test_link_becomes_an_objective_hypothesis_with_evidence(self):
        counts = self._apply({
            "key": "focus_and_rest", "statement": "Low focus may go with too little rest",
            "signals": ["Movement & rest: development area"], "confidence": 0.6,
            "evidence": [{"turn_id": self.turn.pk, "quote": "I just can't focus at work"}],
        })
        self.assertEqual(counts["objective_links"], 1)
        self.assertEqual(counts["evidence"], 1)
        row = UserData.objects.get(data_type=UserDataType.HYPOTHESIS)
        self.assertEqual(row.layer, UserModelLayer.OBJECTIVE)
        self.assertEqual(row.evidence_status, EvidenceStatus.HYPOTHESIS)
        self.assertEqual(row.value["signals"], ["Movement & rest: development area"])

        text = render_user_model(load_user_model(self.user.id))
        self.assertIn("possible link with measured data: Low focus may go with too little rest", text)
        self.assertIn("measured: Movement & rest: development area", text)
        self.assertIn('user said: "I just can\'t focus at work"', text)

    def test_old_style_string_link_still_saved(self):
        self.assertEqual(self._apply("Sleeps less on stressful weeks")["objective_links"], 1)
