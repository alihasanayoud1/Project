"""Observations and hypotheses KAION saves during the conversation
(add_user_data), and their quotes tied to turns at session end."""

from django.contrib.auth.models import User
from django.test import TestCase

from aiflow.core.database.user_model import (
    MAX_IN_SESSION_PATTERNS,
    bind_pending_evidence,
    load_user_model,
)
from aiflow.models import EvidenceStatus, History, UserData, UserDataEvidence, UserDataType, UserSession
from aiflow.tests.test_phase3_events import call_tool
from aiflow.workflow.tools.user_data_tool import add_user_data


class InSessionPatternTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="pattern-user", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="pattern-s1")

    def _add(self, **arguments):
        return call_tool(add_user_data, user_id=self.user.id, session_id="pattern-s1", **arguments)

    def test_observation_is_saved_provisional_with_its_quote(self):
        result = self._add(data_type="observation", value="Freezes when his manager reviews his work",
                           quote="I just freeze when my manager looks at my code", domain="work")
        self.assertTrue(result["success"], result)
        row = UserData.objects.get(pk=result["item_id"])
        self.assertEqual(row.data_type, UserDataType.OBSERVATION)
        self.assertEqual(row.evidence_status, EvidenceStatus.SUPPORTED)
        self.assertEqual(row.session_id, self.session.pk)
        evidence = UserDataEvidence.objects.get(user_data=row)
        self.assertIsNone(evidence.history_id)
        provisional = [item["item_id"] for item in load_user_model(self.user.id)["provisional"]]
        self.assertIn(row.pk, provisional)

    def test_hypothesis_is_a_hypothesis(self):
        result = self._add(data_type="hypothesis", value="Fear of being judged drives the freezing",
                           quote="I hate the feeling that they think I'm bad at this")
        row = UserData.objects.get(pk=result["item_id"])
        self.assertEqual(row.evidence_status, EvidenceStatus.HYPOTHESIS)
        self.assertEqual(row.value["domain"], "other")

    def test_quote_is_required(self):
        result = self._add(data_type="observation", value="Avoids conflict")
        self.assertEqual(result["reason"], "quote_required")

    def test_limit_per_session(self):
        for n in range(MAX_IN_SESSION_PATTERNS):
            self.assertTrue(self._add(data_type="observation", value=f"pattern number {n}",
                                      quote=f"something I said {n}")["success"])
        result = self._add(data_type="observation", value="one more pattern", quote="one more thing")
        self.assertEqual(result["reason"], "session_limit_reached")

    def test_rejected_pattern_is_not_added_again(self):
        result = self._add(data_type="observation", value="Avoids conflict", quote="I never argue")
        UserData.objects.filter(pk=result["item_id"]).update(evidence_status=EvidenceStatus.REJECTED)
        again = self._add(data_type="observation", value="Avoids conflict", quote="I never argue with anyone")
        self.assertEqual(again["reason"], "rejected_by_user")

    def test_quotes_are_bound_to_their_turn_or_dropped(self):
        self._add(data_type="observation", value="Freezes in reviews", quote="I just freeze, honestly!")
        self._add(data_type="hypothesis", value="Wants approval", quote="words the user never said")
        turn = History.objects.create(session=self.session, user_text="Honestly, I just freeze. Every time.",
                                      assistant_text="That sounds hard.")
        bound, dropped = bind_pending_evidence(self.session, [{"id": turn.pk, "user_text": turn.user_text}])
        self.assertEqual((bound, dropped), (1, 1))
        self.assertEqual(UserDataEvidence.objects.get().history_id, turn.pk)
