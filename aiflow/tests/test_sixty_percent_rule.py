"""Flow strategy L5.2: conclusions under 60% are asked about, not assumed."""

from datetime import timedelta

from django.test import SimpleTestCase
from django.utils import timezone

from aiflow.core.managers.continuity import (
    Candidate, certainty, decide_opening, naturalness_gate, score,
)
from aiflow.workflow.prompts.realtime.user_model import (
    append_opening_decision, render_opening_decision, render_user_model,
)


class CertaintyTest(SimpleTestCase):
    def test_values(self):
        self.assertEqual(certainty("confirmed"), 1.0)
        self.assertEqual(certainty("hypothesis"), 0.5)
        self.assertAlmostEqual(certainty("supported", 0.7), 0.56)
        self.assertEqual(certainty("confirmed", 0.6), 0.6)

    def test_uncertain_thread_cannot_lead_the_opening(self):
        now = timezone.now()
        thread = Candidate(key="open_loop:1", kind="event", text="job interview", status="supported",
                           confidence=0.7, salience=1.0, goal_relevance=1.0,
                           due_at=now - timedelta(hours=30), created_at=now - timedelta(days=3))
        score(thread, now)
        self.assertEqual(naturalness_gate(thread, now), "below_60_percent")
        self.assertNotEqual(decide_opening([thread], now).strategy, "continuity")

    def test_certain_thread_still_can(self):
        now = timezone.now()
        thread = Candidate(key="open_loop:1", kind="event", text="job interview", status="confirmed",
                           salience=1.0, goal_relevance=1.0,
                           due_at=now - timedelta(hours=30), created_at=now - timedelta(days=3))
        self.assertEqual(decide_opening([thread], now).strategy, "continuity")


class RenderTest(SimpleTestCase):
    def test_uncertain_item_is_marked(self):
        model = {"validated": [], "open_loops": [], "rejected": [], "unknown": [],
                 "provisional": [
                     {"item_id": 1, "type": "hypothesis", "text": "avoids conflict", "status": "hypothesis",
                      "certainty": 0.5},
                     {"item_id": 2, "type": "observation", "text": "plans ahead", "status": "supported",
                      "certainty": 0.8},
                 ]}
        text = render_user_model(model)
        self.assertIn("avoids conflict (working hypothesis) — below 60%: ask, don't assume", text)
        self.assertNotIn("plans ahead (supported by several signals) — below 60%", text)

    def test_uncertain_context_opening_asks_what_they_want(self):
        opening = {"strategy": "context_available",
                   "thread": {"text": "sleep experiment", "factors": {"E": 0.5}}}
        self.assertIn("ASK WHAT THEY WANT", render_opening_decision(opening))
        opening["thread"]["factors"]["E"] = 0.9
        self.assertIn("NEUTRAL OPENING, CONTEXT READY", render_opening_decision(opening))

    def test_opening_decision_is_mandatory_and_appended_after_other_guidance(self):
        decision = render_opening_decision({
            "strategy": "continuity",
            "thread": {"kind": "event", "text": "the job interview"},
        })
        self.assertIn("controlling instruction for the first assistant greeting", decision)
        prompt = append_opening_decision("Other prompt guidance.", decision)
        self.assertTrue(prompt.endswith(decision + "\n"))
