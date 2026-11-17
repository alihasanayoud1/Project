"""Strengths and resources: stored, labelled, and asked for when unknown."""

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from aiflow.core.database.user_model import load_user_model
from aiflow.models import (
    EvidenceStatus, SessionStatus, UserData, UserDataSource, UserDataType, UserSession,
)
from aiflow.workflow import entity_schema
from aiflow.workflow.prompts.realtime.user_model import render_user_model

GAP_TEXT = "what works for the user"


class StrengthKeysTest(SimpleTestCase):
    def test_resource_keys_are_accepted_and_advertised(self):
        for key in ("resources.strengths", "resources.support", "resources.what_helps"):
            self.assertEqual(entity_schema.resolve_key(key), key)
        self.assertIn("resources.strengths|support|what_helps", entity_schema.key_list())
        self.assertEqual(entity_schema.tier("resources.strengths"), entity_schema.STATIC)

    def test_strength_observation_and_gap_are_rendered(self):
        model = {
            "validated": [], "open_loops": [], "rejected": [],
            "provisional": [{"item_id": 7, "type": "observation", "domain": "strength",
                             "text": "breaks big tasks into steps", "status": "supported"}],
            "unknown": [{"item_id": None, "type": "gap", "text": "what works for the user: …",
                         "status": "unknown"}],
        }
        text = render_user_model(model)
        self.assertIn("[item_id 7] observed strength: breaks big tasks into steps", text)
        self.assertIn("- gap: what works for the user", text)
        self.assertNotIn("item_id None", text)


class StrengthsGapTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="strengths-user", password="x")

    def _closed_sessions(self, n):
        for i in range(n):
            UserSession.objects.create(user=self.user, session_key=f"s-{i}", status=SessionStatus.INACTIVE)

    def _gap(self):
        return [i for i in load_user_model(self.user.id)["unknown"] if GAP_TEXT in i.get("text", "")]

    def test_no_gap_before_enough_sessions(self):
        self._closed_sessions(1)
        self.assertEqual(self._gap(), [])

    def test_gap_after_sessions_with_nothing_known(self):
        self._closed_sessions(2)
        self.assertEqual(len(self._gap()), 1)

    def test_a_stated_strength_closes_the_gap(self):
        self._closed_sessions(2)
        UserData.objects.create(
            user=self.user, data_type=UserDataType.ENTITY_MEMORY, key="resources.strengths",
            value="good at calming people down", source=UserDataSource.USER_EDIT,
            evidence_status=EvidenceStatus.CONFIRMED,
        )
        self.assertEqual(self._gap(), [])

    def test_an_observed_strength_closes_the_gap(self):
        self._closed_sessions(2)
        UserData.objects.create(
            user=self.user, data_type=UserDataType.OBSERVATION, key="plans_ahead",
            value={"statement": "plans the week ahead", "domain": "strength", "evidence": ["x"]},
            source=UserDataSource.SESSION_SYNTHESIS, evidence_status=EvidenceStatus.SUPPORTED,
        )
        self.assertEqual(self._gap(), [])

    def test_a_rejected_strength_does_not_count(self):
        self._closed_sessions(2)
        UserData.objects.create(
            user=self.user, data_type=UserDataType.ENTITY_MEMORY, key="resources.strengths",
            value="patient", source=UserDataSource.USER_EDIT, evidence_status=EvidenceStatus.REJECTED,
        )
        self.assertEqual(len(self._gap()), 1)
