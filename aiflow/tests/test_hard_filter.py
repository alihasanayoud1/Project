"""Retrieval hard filter: reached or dropped goals, the same thread from two
sources, and topics the user asked KAION not to raise."""

from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from aiflow.core.database.user_model import (
    _apply_goal_status,
    apply_session_synthesis,
    goal_status,
    load_user_model,
)
from aiflow.core.managers.continuity import Candidate, decide_opening, deduplicate, hard_filter
from aiflow.core.managers.session_context import _model_candidates
from aiflow.models import UserSession
from aiflow.tests.test_phase3_events import call_tool
from aiflow.workflow.tools.user_data_tool import add_user_data

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=dt_timezone.utc)


def candidate(key, text, *, kind="event", source="open_loop", topics=(), hours_ago=30):
    return Candidate(key=key, kind=kind, text=text, status="confirmed", salience=0.7,
                     created_at=NOW - timedelta(hours=hours_ago), source=source, topics=topics)


class ContinuityFilterTests(SimpleTestCase):
    def test_avoided_topic_is_filtered(self):
        items = [candidate("a", "Talk with my sister about money", topics=("finance_money",)),
                 candidate("b", "Job interview at the bank", topics=("work_goals_challenges",))]
        kept = hard_filter(items, NOW, avoid_topics=("finance_money",))
        self.assertEqual([c.key for c in kept], ["b"])
        self.assertEqual(len(hard_filter(items, NOW)), 2)

    def test_same_thread_from_two_sources_is_kept_once(self):
        items = [candidate("open_loop:1", "job interview at the bank"),
                 candidate("smart_event:7", "Job interview at the bank on Tuesday", source="smart_event")]
        kept = deduplicate(items)
        self.assertEqual([c.key for c in kept], ["smart_event:7"])

    def test_related_but_different_threads_stay(self):
        items = [candidate("goal:1", "Become a team lead", kind="goal", source="goal_state"),
                 candidate("open_loop:2", "Talk to the manager about the team lead role", kind="commitment")]
        self.assertEqual(len(deduplicate(items)), 2)

    def test_decide_opening_passes_the_avoid_list(self):
        items = [candidate("a", "Talk with my sister about money", topics=("finance_money",))]
        decision = decide_opening(items, NOW, avoid_topics=("finance_money",))
        self.assertEqual(decision.ranked, [])

    def test_goal_status_values(self):
        value = _apply_goal_status({}, "achieved")
        self.assertEqual(value["status"], "achieved")
        self.assertIn("closed_at", value)
        self.assertNotIn("closed_at", _apply_goal_status(value, "active"))
        self.assertEqual(goal_status({"status": "nonsense"}), "active")
        self.assertEqual(_apply_goal_status({"status": "achieved"}, "maybe")["status"], "achieved")


class GoalStatusModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="hard-filter", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="hf-s1")

    def _add(self, **arguments):
        return call_tool(add_user_data, user_id=self.user.id, session_id="hf-s1", **arguments)

    def _goal(self, text):
        return self._add(data_type="goal_state", value=text)["item_id"]

    def test_achieved_goal_stays_as_a_success_but_is_no_thread(self):
        goal_id = self._goal("Get a driving licence")
        result = self._add(data_type="progress", value="Passed the test", item_id=goal_id, kind="achieved")
        self.assertTrue(result["success"], result)
        model = load_user_model(self.user.id)
        goal = next(item for item in model["validated"] if item["item_id"] == goal_id)
        self.assertEqual(goal["goal_status"], "achieved")
        self.assertFalse([c for c in _model_candidates(model) if c.item_id == goal_id])
        # No missing Point A / B gaps for a goal that is done.
        self.assertFalse([g for g in model["unknown"] if g.get("item_id") == goal_id])

    def test_abandoned_goal_and_its_open_loop_leave_the_model(self):
        apply_session_synthesis(self.user.id, {
            "goal_changes": [{"key": "learn_piano", "goal": "Learn the piano", "confirmed_by_user": True}],
            "open_loops": [{"key": "piano_teacher", "description": "find a piano teacher",
                            "kind": "commitment", "goal_key": "learn_piano"}],
        }, session=self.session)
        apply_session_synthesis(self.user.id, {
            "progress": [{"goal_key": "learn_piano", "note": "No longer interested", "status": "abandoned"}],
        }, session=self.session)
        model = load_user_model(self.user.id)
        shown = [item["text"] for bucket in ("validated", "provisional", "open_loops") for item in model[bucket]]
        self.assertNotIn("Learn the piano", shown)
        self.assertNotIn("find a piano teacher", shown)
        self.assertEqual(len(model["closed"]), 2)

    def test_goal_taken_up_again_is_active(self):
        goal_id = self._goal("Run a marathon")
        self._add(data_type="progress", value="Gave up", item_id=goal_id, kind="abandoned")
        self._add(data_type="progress", value="Starting again", item_id=goal_id, kind="active")
        model = load_user_model(self.user.id)
        self.assertIn(goal_id, [c.item_id for c in _model_candidates(model)])
