"""Phase 3: event outcomes, recurrence keys, and on-demand recall."""

import inspect
import json
from datetime import timedelta
from unittest.mock import patch

from agents.tool_context import ToolContext
from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from aiflow.core.managers.status_bridge import (
    apply_status_followthrough,
    set_user_utterance,
)
from aiflow.core.managers.smart_event import (
    EVENT_OUTCOME_MAX,
    RECALL_LIMIT,
    RECURRENCE_KEY_MAX,
    EventService,
    coerce_event_outcome,
    get_pending_smart_events,
    normalize_recurrence_key,
)
from aiflow.models import EventStatus, SmartEvent
from aiflow.serializers import SmartEventFilterSerializer, SmartEventSerializer
from aiflow.workflow.agents.realtime import general_agent
from aiflow.workflow.prompts.realtime.smart_event import (
    SMART_EVEANT_PROMOT,
    SMART_EVENT_FOLLOW_UP,
)
from aiflow.workflow.tools.smart_event_tool import (
    UserContext,
    emit_smart_event,
    recall_related_events,
    update_smart_event_status,
)


def call_tool(tool, user_id=None, session_id=None, **arguments):
    """Invoke a function_tool the way the SDK does.

    The agents SDK wraps the implementation in a FunctionTool and exposes only
    on_invoke_tool, so there is no plain callable to reach for.
    """
    ctx = ToolContext(
        context=UserContext(user_id=str(user_id), session_id=str(session_id)),
        tool_name=tool.name,
        tool_call_id="test-call",
        tool_arguments="{}",
    )
    return async_to_sync(tool.on_invoke_tool)(ctx, json.dumps(arguments))


class Phase3EventRecallTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="phase3-user", password="x")
        self.other = User.objects.create_user(username="phase3-other", password="x")
        self.now = timezone.now()

    def _event(self, user, payload, execute_at, status=EventStatus.PENDING, outcome=None, recurrence_key=None):
        return SmartEvent.objects.create(
            user=user,
            event_type="EVENT",
            status=status,
            payload={"raw": payload},
            execute_at=execute_at,
            outcome=outcome,
            recurrence_key=recurrence_key,
        )

    def test_recurrence_key_collapses_to_a_stable_label(self):
        self.assertEqual(normalize_recurrence_key("the gym again"), "gym")
        self.assertEqual(normalize_recurrence_key("Morning run"), "morning_run")
        self.assertIsNone(normalize_recurrence_key("  "))
        self.assertIsNone(normalize_recurrence_key(None))

    def test_outcome_is_one_clipped_line(self):
        self.assertEqual(coerce_event_outcome("  it   stuck  "), "it stuck")
        self.assertIsNone(coerce_event_outcome("   "))
        self.assertEqual(len(coerce_event_outcome("x" * 800)), EVENT_OUTCOME_MAX)

    def test_emit_stores_outcome_and_key_and_old_call_stays_empty(self):
        future = self.now + timedelta(days=1)
        linked = EventService.emit(
            self.user,
            event_type="EVENT",
            payload={"raw": "morning run"},
            execute_at=future,
            outcome="  morning runs finally stuck  ",
            recurrence_key="the gym again",
        )
        self.assertEqual(linked.recurrence_key, "gym")
        self.assertEqual(linked.outcome, "morning runs finally stuck")

        plain = EventService.emit(
            self.user,
            event_type="TASK",
            payload={"raw": "call the clinic"},
            execute_at=future + timedelta(hours=1),
        )
        self.assertIsNone(plain.outcome)
        self.assertIsNone(plain.recurrence_key)

    def test_update_status_positional_prefix_does_not_shift(self):
        future = self.now + timedelta(days=1)
        event = EventService.emit(
            self.user,
            event_type="EVENT",
            payload={"raw": "gym"},
            execute_at=future,
            recurrence_key="gym",
        )
        params = list(inspect.signature(EventService.update_status).parameters.values())
        self.assertEqual(
            [p.name for p in params[:5]],
            ["event_id", "status", "user_response", "execute_at", "payload"],
        )
        self.assertTrue(all(p.default is not inspect.Parameter.empty for p in params[2:5]))
        self.assertTrue(all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in params[5:]))

        updated = EventService.update_status(event.id, "completed", "I did it")
        self.assertEqual(updated.status, "completed")
        self.assertEqual(updated.metadata["user_response"], "I did it")
        self.assertEqual(updated.recurrence_key, "gym")
        self.assertIsNone(updated.outcome)

        with self.assertRaises(TypeError):
            EventService.update_status(event.id, "completed", "I did it", None, None, "not positional")

        updated = EventService.update_status(
            event.id,
            "completed",
            "I did it",
            outcome="it stuck, then travel knocked it off",
        )
        self.assertEqual(updated.metadata["user_response"], "I did it")
        self.assertEqual(updated.outcome, "it stuck, then travel knocked it off")

    def test_always_on_window_stays_24h_and_3_days(self):
        self._event(self.user, "tomorrow gym", self.now + timedelta(hours=5), recurrence_key="gym")
        self._event(self.user, "earlier gym", self.now - timedelta(hours=2), recurrence_key="gym")
        self._event(self.user, "old pending", self.now - timedelta(days=10), recurrence_key="gym")

        recent_closed = self._event(
            self.user,
            "closed gym",
            self.now - timedelta(days=1),
            status=EventStatus.COMPLETED,
            outcome="it stuck",
            recurrence_key="gym",
        )
        old_closed = self._event(
            self.user,
            "ancient gym",
            self.now - timedelta(days=40),
            status=EventStatus.COMPLETED,
            outcome="travel knocked it off",
            recurrence_key="gym",
        )
        SmartEvent.objects.filter(pk=recent_closed.pk).update(updated_at=self.now - timedelta(days=1))
        SmartEvent.objects.filter(pk=old_closed.pk).update(updated_at=self.now - timedelta(days=10))

        pending = get_pending_smart_events.func(self.user, mark_surfaced=False)
        payloads = {row["payload"]["raw"] for row in pending}
        self.assertEqual(payloads, {"tomorrow gym", "earlier gym", "closed gym"})
        closed = next(row for row in pending if row["payload"]["raw"] == "closed gym")
        self.assertEqual(closed["outcome"], "it stuck")

    def test_recall_returns_a_few_similar_events_of_any_age(self):
        for days, outcome in (
            (100, "morning runs finally stuck"),
            (40, "travel knocked it off"),
            (20, "started again"),
            (12, "skipped a week"),
            (9, "back on it"),
            (6, "kept the streak"),
        ):
            self._event(
                self.user,
                "gym session",
                self.now - timedelta(days=days),
                status=EventStatus.COMPLETED,
                outcome=outcome,
                recurrence_key="gym",
            )
        self._event(
            self.user,
            "flight to Berlin",
            self.now - timedelta(days=3),
            status=EventStatus.COMPLETED,
            outcome="went well",
            recurrence_key="travel",
        )
        self._event(
            self.other,
            "gym session",
            self.now - timedelta(days=1),
            status=EventStatus.COMPLETED,
            outcome="someone else's gym",
            recurrence_key="gym",
        )

        matches = EventService.recall_related(self.user, "the gym again")
        self.assertEqual(len(matches), 3)
        self.assertTrue(all(row["recurrence_key"] == "gym" for row in matches))
        self.assertEqual(
            [row["outcome"] for row in matches],
            ["kept the streak", "back on it", "skipped a week"],
        )
        self.assertNotIn("someone else's gym", [row["outcome"] for row in matches])
        self.assertNotIn("went well", [row["outcome"] for row in matches])

    def test_recall_finds_an_old_event_that_has_no_key_yet(self):
        self._event(
            self.user,
            "back to the gym after the trip",
            self.now - timedelta(days=80),
            status=EventStatus.COMPLETED,
            outcome="it stuck, then travel knocked it off",
        )
        self._event(
            self.user,
            "flight to Berlin",
            self.now - timedelta(days=3),
            status=EventStatus.COMPLETED,
            outcome="went well",
            recurrence_key="travel",
        )

        matches = EventService.recall_related(self.user, "gym")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["outcome"], "it stuck, then travel knocked it off")
        self.assertIsNone(matches[0]["recurrence_key"])

    def test_recall_needs_a_real_query_and_a_real_user(self):
        self._event(
            self.user,
            "gym session",
            self.now - timedelta(days=30),
            status=EventStatus.COMPLETED,
            outcome="it stuck",
            recurrence_key="gym",
        )
        for query in ("", "   ", "\n\t", None, 42):
            self.assertEqual(EventService.recall_related(self.user, query), [])
        self.assertEqual(EventService.recall_related(None, "gym"), [])
        self.assertEqual(EventService.recall_related(self.user.id + 9999, "gym"), [])

    def test_recall_never_returns_another_users_events(self):
        for days in (2, 20, 90):
            self._event(
                self.other,
                "gym session",
                self.now - timedelta(days=days),
                status=EventStatus.COMPLETED,
                outcome="not mine",
                recurrence_key="gym",
            )
        self.assertEqual(EventService.recall_related(self.user, "gym"), [])

    def test_recall_stays_capped_even_when_a_caller_asks_for_more(self):
        for days in range(1, 13):
            self._event(
                self.user,
                f"gym session {days}",
                self.now - timedelta(days=days),
                status=EventStatus.COMPLETED,
                outcome=f"week {days}",
            )
        self.assertEqual(RECALL_LIMIT, 3)
        self.assertEqual(len(EventService.recall_related(self.user, "gym")), RECALL_LIMIT)
        self.assertEqual(len(EventService.recall_related(self.user, "gym", limit=50)), RECALL_LIMIT)
        self.assertEqual(len(EventService.recall_related(self.user, "gym", limit=0)), RECALL_LIMIT)
        self.assertEqual(len(EventService.recall_related(self.user, "gym", limit=1)), 1)

    def test_recall_puts_the_same_key_ahead_of_loose_word_matches(self):
        keyed = self._event(
            self.user,
            "gym session",
            self.now - timedelta(days=120),
            status=EventStatus.COMPLETED,
            outcome="morning runs finally stuck",
            recurrence_key="gym",
        )
        self._event(
            self.user,
            "gym class trial",
            self.now - timedelta(days=2),
            status=EventStatus.COMPLETED,
            outcome="skipped it",
        )
        self._event(
            self.user,
            "gym class trial",
            self.now - timedelta(days=1),
            status=EventStatus.COMPLETED,
            outcome="went once",
        )

        matches = EventService.recall_related(self.user, "gym")
        self.assertEqual(matches[0]["id"], str(keyed.id))
        self.assertEqual([row["outcome"] for row in matches[1:]], ["went once", "skipped it"])

    def test_recall_orders_loose_matches_newest_first(self):
        for days, outcome in ((50, "oldest"), (5, "newest"), (25, "middle")):
            self._event(
                self.user,
                "gym session",
                self.now - timedelta(days=days),
                status=EventStatus.COMPLETED,
                outcome=outcome,
            )
        matches = EventService.recall_related(self.user, "gym")
        self.assertEqual([row["outcome"] for row in matches], ["newest", "middle", "oldest"])
        times = [row["execute_at"] for row in matches]
        self.assertEqual(times, sorted(times, reverse=True))

    def test_recall_finds_an_event_by_its_outcome_words_alone(self):
        self._event(
            self.user,
            "two weeks off work",
            self.now - timedelta(days=60),
            status=EventStatus.COMPLETED,
            outcome="the gym habit survived the break",
        )
        matches = EventService.recall_related(self.user, "gym")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["outcome"], "the gym habit survived the break")

    def test_recall_uses_the_habit_named_at_the_end_of_a_long_question(self):
        gym = self._event(
            self.user,
            "gym session",
            self.now - timedelta(days=21),
            status=EventStatus.COMPLETED,
            outcome="travel knocked it off",
            recurrence_key="gym",
        )
        query = (
            "Work is piled up again. Same week. I slept badly one night and "
            "a bit better the next. The afternoon is meetings. "
            "I've been thinking about getting back to the gym. "
            "Morning runs again. I want that back. "
            "What happened the last times I tried?"
        )
        rows = EventService.recall_related(self.user, query)
        self.assertIn(str(gym.id), [row["id"] for row in rows])

    def test_recall_returns_nothing_for_an_unrelated_query(self):
        self._event(
            self.user,
            "gym session",
            self.now - timedelta(days=30),
            status=EventStatus.COMPLETED,
            outcome="it stuck",
            recurrence_key="gym",
        )
        self.assertEqual(EventService.recall_related(self.user, "dentist appointment"), [])

    def test_recall_reaches_pending_events_outside_the_always_on_window(self):
        old_pending = self._event(
            self.user,
            "gym session",
            self.now - timedelta(days=45),
            recurrence_key="gym",
        )
        window = get_pending_smart_events.func(self.user, mark_surfaced=False)
        self.assertEqual(window, [])

        matches = EventService.recall_related(self.user, "gym")
        self.assertEqual([row["id"] for row in matches], [str(old_pending.id)])
        self.assertEqual(matches[0]["status"], EventStatus.PENDING)
        self.assertIsNone(matches[0]["outcome"])

    def test_recurrence_key_is_idempotent_and_capped(self):
        repeated = normalize_recurrence_key("gym " * 30)
        self.assertLessEqual(len(repeated), RECURRENCE_KEY_MAX)
        self.assertEqual(normalize_recurrence_key(repeated), repeated)
        for raw in ("the gym again", "Morning run", "a" * 120, "weekly team sync " * 8, "the again"):
            once = normalize_recurrence_key(raw)
            self.assertLessEqual(len(once), RECURRENCE_KEY_MAX)
            self.assertEqual(normalize_recurrence_key(once), once)

    def test_outcome_collapses_whitespace_and_refuses_non_text(self):
        self.assertEqual(coerce_event_outcome("it stuck,\n  then travel\tknocked it off"),
                         "it stuck, then travel knocked it off")
        self.assertIsNone(coerce_event_outcome(None))
        self.assertIsNone(coerce_event_outcome({"raw": "it stuck"}))
        self.assertIsNone(coerce_event_outcome(7))

    def test_update_status_without_the_new_kwargs_keeps_what_is_stored(self):
        event = self._event(
            self.user,
            "gym",
            self.now + timedelta(days=1),
            outcome="it stuck",
            recurrence_key="gym",
        )
        updated = EventService.update_status(event.id, "completed", "done")
        self.assertEqual(updated.outcome, "it stuck")
        self.assertEqual(updated.recurrence_key, "gym")

        blanked = EventService.update_status(
            event.id,
            "completed",
            "done",
            outcome="   ",
            recurrence_key="",
        )
        self.assertEqual(blanked.outcome, "it stuck")
        self.assertEqual(blanked.recurrence_key, "gym")

        event.refresh_from_db()
        self.assertEqual(event.outcome, "it stuck")
        self.assertEqual(event.recurrence_key, "gym")

        wiped = EventService.update_status(event.id, "completed", "done", payload="")
        self.assertEqual(wiped.payload, {"raw": "gym"})

    def test_update_status_on_a_missing_event_returns_none(self):
        self.assertIsNone(
            EventService.update_status(
                "00000000-0000-0000-0000-000000000000",
                "completed",
                "done",
                outcome="it stuck",
            )
        )

    def test_emit_still_refuses_past_missing_and_unparseable_times(self):
        for execute_at in (None, "", "next tuesday-ish", self.now - timedelta(minutes=1), 12345):
            self.assertIsNone(
                EventService.emit(
                    self.user,
                    event_type="EVENT",
                    payload={"raw": "gym"},
                    execute_at=execute_at,
                    outcome="it stuck",
                    recurrence_key="gym",
                )
            )
        self.assertEqual(SmartEvent.objects.filter(user=self.user).count(), 0)

    def test_serializer_hides_the_new_columns(self):
        self.assertNotIn("outcome", SmartEventSerializer.Meta.fields)
        self.assertNotIn("recurrence_key", SmartEventSerializer.Meta.fields)

    def test_prompts_name_the_tool_and_still_format(self):
        block = SMART_EVEANT_PROMOT.format(current_datetime="now", current_timezone="UTC")
        follow = SMART_EVENT_FOLLOW_UP.format(
            current_datetime="now",
            current_timezone="UTC",
            smart_events=[],
        )
        self.assertIn("recall_related_events", block)
        self.assertIn("FIRST action of the turn", block)
        self.assertIn("let me check", block)
        self.assertIn("let me think", block)
        self.assertIn("recurrence_key", block)
        self.assertNotIn("my records show", block.lower())
        self.assertIn("24 hours", follow)
        self.assertIn("3 days", follow)


class Phase3StatusFollowthroughTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="phase3-status-user", password="x")
        self.now = timezone.now()

    def _pending(self, payload, key, days=1):
        return SmartEvent.objects.create(
            user=self.user,
            event_type="EVENT",
            status=EventStatus.PENDING,
            payload={"raw": payload},
            execute_at=self.now + timedelta(days=days),
            recurrence_key=key,
        )

    def test_going_to_the_gym_and_sticking_completes_that_row(self):
        gym = self._pending("gym session", "gym")
        self._pending("dentist appointment", "dentist", days=2)
        note = apply_status_followthrough(
            self.user.id,
            "I went to the gym this morning. It actually stuck.",
        )
        gym.refresh_from_db()
        self.assertEqual(gym.status, "completed")
        self.assertEqual(gym.outcome, "stuck this time")
        self.assertIn("completed", note)
        dentist = SmartEvent.objects.get(recurrence_key="dentist", user=self.user)
        self.assertEqual(dentist.status, "pending")

    def test_wanting_it_to_stick_does_not_complete(self):
        gym = self._pending("gym session", "gym")
        note = apply_status_followthrough(
            self.user.id,
            "I want that slot to stick this time.",
        )
        gym.refresh_from_db()
        self.assertEqual(gym.status, "pending")
        self.assertIsNone(note)

    def test_cancel_that_uses_the_plan_just_named(self):
        gym = self._pending("gym session", "gym")
        dentist = self._pending("dentist appointment", "dentist", days=2)
        note = apply_status_followthrough(
            self.user.id,
            "Actually, cancel that. Don't bring it up.",
            "I have a dentist appointment Thursday at 3. It's just a cleaning.",
        )
        dentist.refresh_from_db()
        gym.refresh_from_db()
        self.assertEqual(dentist.status, "cancelled")
        self.assertEqual(gym.status, "pending")
        self.assertIn("cancelled", note)

    def test_leaving_the_topic_does_not_cancel(self):
        dentist = self._pending("dentist appointment", "dentist")
        note = apply_status_followthrough(
            self.user.id,
            "Deadlines are the same. I'll leave it there.",
            "I have a dentist appointment Thursday at 3.",
        )
        dentist.refresh_from_db()
        self.assertEqual(dentist.status, "pending")
        self.assertIsNone(note)

    def test_a_blank_new_plan_keeps_the_utterance(self):
        event = SmartEvent.objects.create(
            user=self.user,
            event_type="EVENT",
            status=EventStatus.PENDING,
            payload={"raw": ""},
            execute_at=self.now + timedelta(hours=2),
        )
        apply_status_followthrough(
            self.user.id,
            "I have a dentist appointment Thursday at 3.",
        )
        event.refresh_from_db()
        self.assertIn("dentist", event.payload["raw"])
        self.assertEqual(event.status, "pending")


class Phase3SmartEventToolTest(TransactionTestCase):
    # The tools reach the DB through channels' database_sync_to_async, which
    # closes stale connections; TestCase's outer atomic block cannot survive
    # that, so these run without one.
    def setUp(self):
        self.user = User.objects.create_user(username="phase3-tool-user", password="x")
        self.other = User.objects.create_user(username="phase3-tool-other", password="x")
        self.now = timezone.now()

    def _closed(self, user, payload, days_ago, outcome, recurrence_key=None):
        return SmartEvent.objects.create(
            user=user,
            event_type="EVENT",
            status=EventStatus.COMPLETED,
            payload={"raw": payload},
            execute_at=self.now - timedelta(days=days_ago),
            outcome=outcome,
            recurrence_key=recurrence_key,
        )

    def test_recall_tool_returns_the_context_users_matches(self):
        mine = self._closed(self.user, "gym session", 90, "it stuck", "gym")
        self._closed(self.other, "gym session", 2, "not mine", "gym")

        result = call_tool(recall_related_events, user_id=self.user.id, session_id="s1", query="the gym again")
        self.assertEqual(result["query"], "the gym again")
        self.assertEqual([row["id"] for row in result["matches"]], [str(mine.id)])
        self.assertEqual(result["matches"][0]["outcome"], "it stuck")
        self.assertEqual(result["outcomes"], ["it stuck"])
        self.assertNotIn("error", result)

    def test_recall_tool_returns_no_matches_for_a_blank_query(self):
        self._closed(self.user, "gym session", 90, "it stuck", "gym")
        result = call_tool(recall_related_events, user_id=self.user.id, session_id="s1", query="   ")
        self.assertEqual(result["matches"], [])

    def test_recall_tool_reports_an_error_instead_of_raising(self):
        with patch.object(EventService, "recall_related", side_effect=RuntimeError("boom")):
            result = call_tool(recall_related_events, user_id=self.user.id, session_id="s1", query="gym")
        self.assertEqual(result["matches"], [])
        self.assertIn("boom", result["error"])

    def test_emit_tool_forwards_outcome_and_recurrence_key(self):
        result = call_tool(
            emit_smart_event,
            user_id=self.user.id,
            session_id="s1",
            event_type="EVENT",
            payload="morning run",
            execute_at=(self.now + timedelta(days=1)).isoformat(),
            outcome="  morning runs finally stuck  ",
            recurrence_key="the gym again",
        )
        self.assertTrue(result["success"])
        event = SmartEvent.objects.get(id=result["event"]["id"])
        self.assertEqual(event.user, self.user)
        self.assertEqual(event.outcome, "morning runs finally stuck")
        self.assertEqual(event.recurrence_key, "gym")

    def test_emit_tool_fills_a_blank_payload_from_the_utterance(self):
        set_user_utterance(self.user.id, "I have a dentist appointment Thursday at 3.")
        result = call_tool(
            emit_smart_event,
            user_id=self.user.id,
            session_id="s1",
            event_type="EVENT",
            payload="",
            execute_at=(self.now + timedelta(days=1)).isoformat(),
        )
        self.assertTrue(result["success"])
        event = SmartEvent.objects.get(id=result["event"]["id"])
        self.assertIn("dentist", event.payload["raw"])

    def test_emit_tool_skips_a_past_time_and_writes_nothing(self):
        result = call_tool(
            emit_smart_event,
            user_id=self.user.id,
            session_id="s1",
            event_type="EVENT",
            payload="morning run",
            execute_at=(self.now - timedelta(days=1)).isoformat(),
            recurrence_key="gym",
        )
        self.assertFalse(result["success"])
        self.assertTrue(result["skipped"])
        self.assertEqual(SmartEvent.objects.filter(user=self.user).count(), 0)

    def test_update_tool_forwards_outcome_and_recurrence_key_as_kwargs(self):
        event = SmartEvent.objects.create(
            user=self.user,
            event_type="EVENT",
            status=EventStatus.PENDING,
            payload={"raw": "gym"},
            execute_at=self.now + timedelta(days=1),
        )
        result = call_tool(
            update_smart_event_status,
            user_id=self.user.id,
            session_id="s1",
            event_id=str(event.id),
            status="completed",
            user_response="I did it",
            outcome="it stuck, then travel knocked it off",
            recurrence_key="the gym again",
        )
        self.assertTrue(result["success"])
        event.refresh_from_db()
        self.assertEqual(event.status, "completed")
        self.assertEqual(event.metadata["user_response"], "I did it")
        self.assertEqual(event.outcome, "it stuck, then travel knocked it off")
        self.assertEqual(event.recurrence_key, "gym")

    def test_update_tool_reports_a_missing_event(self):
        result = call_tool(
            update_smart_event_status,
            user_id=self.user.id,
            session_id="s1",
            event_id="00000000-0000-0000-0000-000000000000",
            status="completed",
        )
        self.assertFalse(result["success"])
        self.assertEqual(result["error"], "Event not found")


class Phase3AgentWiringTest(TestCase):
    BASE_TOOLS = [
        "end_session",
        "get_best_guardrail",
        "apply_guardrail",
        "search_conversation_memory",
        "fetch_game",
        "submit_game",
        "fetch_topic",
        "submit_answer",
    ]

    def _tool_names(self, enabled):
        with patch.object(general_agent, "ENABLE_SMARTEVENT", enabled):
            agent = general_agent.GeneralAgent(
                user_id="1",
                session_id="s1",
                last_summary="",
                other_summaries="",
            )
        return [tool.name for tool in agent.additional_tools]

    def test_recall_tool_is_registered_when_smart_events_are_enabled(self):
        self.assertEqual(
            self._tool_names(True),
            self.BASE_TOOLS + ["emit_smart_event", "update_smart_event_status", "recall_related_events"],
        )

    def test_tool_list_is_untouched_when_smart_events_are_off(self):
        self.assertEqual(self._tool_names(False), self.BASE_TOOLS)


class Phase3EventApiTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="phase3-api-user", password="x")
        SmartEvent.objects.create(
            user=self.user,
            event_type="EVENT",
            status=EventStatus.COMPLETED,
            payload={"raw": "gym session"},
            execute_at=timezone.now() + timedelta(days=1),
            outcome="it stuck",
            recurrence_key="gym",
        )

    def test_filter_serializer_fields_are_unchanged(self):
        self.assertEqual(
            set(SmartEventFilterSerializer().fields),
            {"user_id", "session_id", "status", "event_type", "date_from", "date_to"},
        )

    def test_api_response_shape_still_excludes_the_new_columns(self):
        response = self.client.get("/aiflow/smart_events", {"user_id": self.user.id})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {"count", "next", "previous", "results"})
        self.assertEqual(body["count"], 1)
        row = body["results"][0]
        self.assertEqual(set(row), set(SmartEventSerializer.Meta.fields))
        self.assertNotIn("outcome", row)
        self.assertNotIn("recurrence_key", row)
