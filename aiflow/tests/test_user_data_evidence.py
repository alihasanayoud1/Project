"""Conclusions linked to the user's own words (evidence behind every discussion)."""

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from aiflow.core.database.user_model import (
    apply_session_synthesis, checked_evidence, load_user_model,
)
from aiflow.models import History, UserData, UserDataEvidence, UserDataType, UserSession
from aiflow.workflow.prompts.realtime.user_model import render_user_model

TURN_TEXT = "Honestly, I always freeze when my manager reviews my work!"


class CheckedEvidenceTest(SimpleTestCase):
    turns = {11: TURN_TEXT, 12: "Fine."}

    def test_exact_quote_is_kept_despite_punctuation_and_case(self):
        [item] = checked_evidence([{"turn_id": 11, "quote": "i always freeze when my manager reviews"}], self.turns)
        self.assertEqual(item["history_id"], 11)
        self.assertEqual(item["stance"], "supports")

    def test_paraphrase_other_turn_and_unknown_turn_are_dropped(self):
        raw = [
            {"turn_id": 11, "quote": "freezes when judged"},          # paraphrase
            {"turn_id": 12, "quote": "I always freeze"},              # wrong turn
            {"turn_id": 99, "quote": "I always freeze"},              # not this session
            "an old-style plain string",
        ]
        self.assertEqual(checked_evidence(raw, self.turns), [])

    def test_contradicting_quote_and_limit(self):
        raw = [{"turn_id": 11, "quote": "I always freeze", "stance": "contradicts"}] * 5
        checked = checked_evidence(raw, self.turns)
        self.assertEqual(len(checked), 3)
        self.assertEqual(checked[0]["stance"], "contradicts")

    def test_quote_is_rendered_under_its_line(self):
        model = {"validated": [], "open_loops": [], "rejected": [], "unknown": [],
                 "provisional": [{"item_id": 5, "type": "observation", "text": "freezes when judged",
                                  "status": "supported", "quote": "I always freeze"}]}
        self.assertIn('  user said: "I always freeze"', render_user_model(model))


class EvidenceSavedTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="evidence-user", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="ev-s1")
        self.turn = History.objects.create(user=self.user, session=self.session,
                                           user_text=TURN_TEXT, assistant_text="…")
        self.turns = [{"id": self.turn.pk, "user_text": TURN_TEXT}]

    def _synthesis(self, quote):
        return {"observations": [{
            "key": "freezes_when_judged", "statement": "Freezes when work is judged", "domain": "work",
            "evidence": [{"turn_id": self.turn.pk, "quote": quote}],
        }]}

    def test_checked_quote_is_linked_to_its_turn_and_reaches_the_model(self):
        counts = apply_session_synthesis(self.user.id, self._synthesis("I always freeze when my manager"),
                                         session=self.session, turns=self.turns)
        self.assertEqual(counts["evidence"], 1)
        evidence = UserDataEvidence.objects.get()
        self.assertEqual(evidence.history_id, self.turn.pk)
        self.assertEqual(evidence.session_id, self.session.pk)
        row = UserData.objects.get(data_type=UserDataType.OBSERVATION)
        self.assertEqual(row.value["evidence"], ["I always freeze when my manager"])
        [item] = load_user_model(self.user.id)["provisional"]
        self.assertEqual(item["quote"], "I always freeze when my manager")

    def test_invented_quote_is_not_saved(self):
        counts = apply_session_synthesis(self.user.id, self._synthesis("I hate my job"),
                                         session=self.session, turns=self.turns)
        self.assertEqual(counts["evidence"], 0)
        self.assertFalse(UserDataEvidence.objects.exists())

    def test_same_quote_twice_is_kept_once_and_evidence_accumulates(self):
        apply_session_synthesis(self.user.id, self._synthesis("I always freeze"), session=self.session, turns=self.turns)
        apply_session_synthesis(self.user.id, self._synthesis("I always freeze"), session=self.session, turns=self.turns)
        self.assertEqual(UserDataEvidence.objects.count(), 1)
        apply_session_synthesis(self.user.id, self._synthesis("when my manager reviews my work"),
                                session=self.session, turns=self.turns)
        self.assertEqual(UserDataEvidence.objects.count(), 2)

    def test_old_style_string_evidence_still_works(self):
        synthesis = {"observations": [{"key": "k", "statement": "s", "evidence": ["a paraphrase"]}]}
        apply_session_synthesis(self.user.id, synthesis, session=self.session)
        self.assertEqual(UserData.objects.get(data_type=UserDataType.OBSERVATION).value["evidence"], ["a paraphrase"])
