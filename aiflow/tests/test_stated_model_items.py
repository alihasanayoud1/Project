"""Goals, open loops and progress saved in the turn the user states them."""

from django.contrib.auth.models import User
from django.test import TestCase

from aiflow.core.database.user_model import apply_session_synthesis, load_user_model
from aiflow.models import EvidenceStatus, UserData, UserDataType, UserSession
from aiflow.tests.test_phase3_events import call_tool
from aiflow.workflow.tools.user_data_tool import add_user_data


class StatedModelItemsTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="stated-user", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="stated-s1")

    def _add(self, **arguments):
        return call_tool(add_user_data, user_id=self.user.id, session_id="stated-s1", **arguments)

    def _goals(self):
        return UserData.objects.filter(user=self.user, data_type=UserDataType.GOAL_STATE, is_active=True)

    def test_goal_is_saved_confirmed_with_its_parts(self):
        result = self._add(data_type="goal_state", value="Become a team lead",
                           point_a="senior developer", barrier="avoids hard conversations")
        self.assertTrue(result["success"], result)
        row = self._goals().get()
        self.assertEqual(row.evidence_status, EvidenceStatus.CONFIRMED)
        self.assertEqual(row.value["point_a"], "senior developer")
        self.assertEqual(row.value["user_barrier"], "avoids hard conversations")
        self.assertEqual(row.session_id, self.session.pk)

    def test_same_goal_again_fills_in_a_part_without_a_copy(self):
        self._add(data_type="goal_state", value="Become a team lead", point_a="senior developer")
        self._add(data_type="goal_state", value="Become a team lead", point_b="leading a team of five")
        row = self._goals().get()
        self.assertEqual(row.value["point_a"], "senior developer")
        self.assertEqual(row.value["point_b"], "leading a team of five")

    def test_goal_is_in_the_model_right_away(self):
        self._add(data_type="goal_state", value="Run a half marathon")
        texts = [item["text"] for item in load_user_model(self.user.id)["validated"]]
        self.assertIn("Run a half marathon", texts)

    def test_synthesis_reusing_the_key_updates_the_same_goal(self):
        result = self._add(data_type="goal_state", value="Become a team lead")
        apply_session_synthesis(self.user.id, {"goal_changes": [
            {"key": result["key"], "goal": "Become a team lead", "point_b": "leading a team"},
        ]}, session=self.session)
        row = self._goals().get()
        self.assertEqual(row.value["point_b"], "leading a team")
        # The user's own statement is not downgraded by the synthesis.
        self.assertEqual(row.evidence_status, EvidenceStatus.CONFIRMED)

    def test_open_loop_kinds(self):
        ok = self._add(data_type="open_loop", value="Go to bed earlier this week", kind="commitment")
        self.assertTrue(ok["success"], ok)
        loop = UserData.objects.get(user=self.user, data_type=UserDataType.OPEN_LOOP)
        self.assertEqual(loop.value["kind"], "commitment")
        # A dated plan is a smart event, not an open loop.
        self.assertEqual(
            self._add(data_type="open_loop", value="Interview", kind="event")["reason"], "invalid_kind",
        )

    def test_progress_on_a_goal(self):
        goal = self._add(data_type="goal_state", value="Run a half marathon")
        result = self._add(data_type="progress", value="ran 10 km for the first time", item_id=goal["item_id"])
        self.assertTrue(result["success"], result)
        self.assertEqual(self._goals().get().value["progress"][-1]["note"], "ran 10 km for the first time")

    def test_progress_needs_an_existing_goal(self):
        self.assertEqual(self._add(data_type="progress", value="x", item_id=999999)["reason"], "goal_not_found")

    def test_empty_value_is_refused(self):
        self.assertEqual(self._add(data_type="goal_state", value="  ")["reason"], "invalid_value")
