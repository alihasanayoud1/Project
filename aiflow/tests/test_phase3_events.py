"""Phase 3: event outcomes, recurrence keys, and on-demand recall."""

import inspect
import json
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from agents.tool_context import ToolContext
from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from aiflow.core.managers.smart_event import (
    EVENT_OUTCOME_MAX,
    RECALL_LIMIT,
    RECURRENCE_KEY_MAX,
    EventService,
    coerce_event_outcome,
    get_pending_smart_events,
    normalize_recurrence_key,
)
from aiflow.models import (
    EventStatus,
    SmartEvent,
    UserData,
    UserDataActor,
    UserDataType,
    UserEntityMemory,
    UserSession,
)
from aiflow.serializers import SmartEventFilterSerializer, SmartEventSerializer
from aiflow.workflow.agents.realtime import general_agent
from aiflow.workflow.agents.base.smart_event_extraction import parse_extraction
from aiflow.workflow.agents.base.session_synthesis import SessionSynthesis, _normalise
from aiflow.workflow.prompts.realtime.smart_event import (
    SMART_EVEANT_PROMOT,
    SMART_EVENT_FOLLOW_UP,
)
from aiflow.workflow.tools import user_data_tool
from aiflow.workflow.tools.user_data_tool import add_user_data, update_user_data


@dataclass
class UserContext:
    user_id: str
    session_id: str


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
                recurrence_key="gym",
            )
        self.assertEqual(RECALL_LIMIT, 3)
        self.assertEqual(len(EventService.recall_related(self.user, "gym")), RECALL_LIMIT)
        self.assertEqual(len(EventService.recall_related(self.user, "gym", limit=50)), RECALL_LIMIT)
        self.assertEqual(len(EventService.recall_related(self.user, "gym", limit=0)), RECALL_LIMIT)
        self.assertEqual(len(EventService.recall_related(self.user, "gym", limit=1)), 1)

    def test_recall_orders_matches_newest_first(self):
        for days, outcome in ((50, "oldest"), (5, "newest"), (25, "middle")):
            self._event(
                self.user,
                "gym session",
                self.now - timedelta(days=days),
                status=EventStatus.COMPLETED,
                outcome=outcome,
                recurrence_key="gym",
            )
        matches = EventService.recall_related(self.user, "gym")
        self.assertEqual([row["outcome"] for row in matches], ["newest", "middle", "oldest"])
        times = [row["execute_at"] for row in matches]
        self.assertEqual(times, sorted(times, reverse=True))

    def test_recall_matches_the_exact_key_only_not_loose_words(self):
        self._event(
            self.user,
            "back to the gym after the trip",
            self.now - timedelta(days=80),
            status=EventStatus.COMPLETED,
            outcome="the gym habit survived the break",
        )
        self.assertEqual(EventService.recall_related(self.user, "gym"), [])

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
        self.assertIn('add_user_data(data_type="smart_event"', block)
        self.assertIn('get_user_data(data_type="smart_event")', block)
        self.assertIn("FIRST action", block)
        self.assertIn("let me check", block)
        self.assertIn("let me think", block)
        self.assertIn("recurrence_key", block)
        self.assertNotIn("my records show", block.lower())
        self.assertIn("7 days", follow)
        self.assertIn("3 days", follow)
        self.assertIn("EXPIRED", block)
        self.assertIn("update_user_data", block)
        self.assertIn("NEVER call add_user_data", block)
        self.assertIn("remind_at", block)
        self.assertIn('reminders="off"', block)
        self.assertIn("pass this as item_id to update_user_data", follow)
        for removed in ("emit_smart_event", "update_smart_event_status", "recall_related_events"):
            self.assertNotIn(removed, block)
            self.assertNotIn(removed, follow)


class AddUserDataToolTest(TransactionTestCase):
    # The tool reaches the DB through channels' database_sync_to_async, which
    # closes stale connections; TestCase's outer atomic block cannot survive
    # that, so these run without one.
    def setUp(self):
        self.user = User.objects.create_user(username="add-tool-user", password="x")
        self.session = UserSession.objects.create(user=self.user, session_key="add-s1")
        self.now = timezone.now()
        patcher = patch.object(user_data_tool, "ENABLE_SMARTEVENT", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _add(self, **arguments):
        return call_tool(add_user_data, user_id=self.user.id, session_id="add-s1", **arguments)

    def test_entity_fact_is_saved_and_mirrored_into_the_user_model(self):
        result = self._add(data_type="entity_memory", key="professional.job", value="  nurse  ")
        self.assertTrue(result["success"], result)
        memory = UserEntityMemory.objects.get(user=self.user)
        self.assertEqual(memory.entities["professional"]["job"], "nurse")
        row = UserData.objects.get(pk=result["item_id"])
        self.assertEqual(row.data_type, UserDataType.ENTITY_MEMORY)
        self.assertEqual(row.key, "professional.job")
        self.assertEqual(row.value, "nurse")
        self.assertEqual(row.last_changed_by, UserDataActor.USER)
        self.assertEqual(row.session, self.session)

    def test_entity_fact_keeps_sibling_fields(self):
        self._add(data_type="entity_memory", key="location.city", value="Amman")
        self._add(data_type="entity_memory", key="location.country", value="Jordan")
        memory = UserEntityMemory.objects.get(user=self.user)
        self.assertEqual(memory.entities["location"], {"city": "Amman", "country": "Jordan"})

    def test_unknown_key_and_empty_value_are_refused(self):
        self.assertEqual(
            self._add(data_type="entity_memory", key="secrets.password", value="x")["reason"],
            "unsupported_key",
        )
        self.assertEqual(
            self._add(data_type="entity_memory", key="professional.job", value="  ")["reason"],
            "invalid_value",
        )
        self.assertEqual(self._add(data_type="kpi_result", value="x")["reason"], "unsupported_data_type")
        self.assertFalse(UserEntityMemory.objects.filter(user=self.user).exists())

    def test_invalid_speaking_value_is_rejected(self):
        result = self._add(data_type="entity_memory", key="speaking.tone", value="sarcastic")
        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "value_rejected")

    def test_smart_event_is_created_and_mirrored_into_the_user_model(self):
        result = self._add(
            data_type="smart_event",
            value="morning run",
            execute_at=(self.now + timedelta(days=1)).isoformat(),
            event_type="task",
            recurrence_key="the gym again",
        )
        self.assertTrue(result["success"], result)
        event = SmartEvent.objects.get(id=result["key"])
        self.assertEqual(event.user, self.user)
        self.assertEqual(event.session, self.session)
        self.assertEqual(event.event_type, "TASK")
        self.assertEqual(event.payload, {"raw": "morning run"})
        self.assertEqual(event.recurrence_key, "gym")
        row = UserData.objects.get(pk=result["item_id"])
        self.assertEqual(row.data_type, UserDataType.SMART_EVENT)
        self.assertEqual(row.key, str(event.id))

    def test_explicit_reminder_is_stored_as_reminder_type(self):
        result = self._add(
            data_type="smart_event",
            value="call my mother",
            execute_at=(self.now + timedelta(days=1)).isoformat(),
            event_type="reminder",
        )
        self.assertTrue(result["success"], result)
        event = SmartEvent.objects.get(id=result["key"])
        self.assertEqual(event.event_type, "REMINDER")

    def test_session_close_extractor_preserves_reminder_type(self):
        extracted = parse_extraction({
            "events": [{
                "value": "call my mother",
                "date": (self.now + timedelta(days=1)).date().isoformat(),
                "time": None,
                "event_type": "reminder",
            }],
        })

        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0]["event_type"], "REMINDER")

    def test_smart_event_with_a_past_time_writes_nothing(self):
        result = self._add(
            data_type="smart_event",
            value="morning run",
            execute_at=(self.now - timedelta(days=1)).isoformat(),
        )
        self.assertFalse(result["success"])
        self.assertTrue(result["skipped"])
        self.assertEqual(SmartEvent.objects.filter(user=self.user).count(), 0)

    def test_smart_event_is_refused_when_smart_events_are_off(self):
        with patch.object(user_data_tool, "ENABLE_SMARTEVENT", False):
            result = self._add(
                data_type="smart_event",
                value="morning run",
                execute_at=(self.now + timedelta(days=1)).isoformat(),
            )
        self.assertEqual(result["reason"], "smart_events_disabled")
        self.assertEqual(SmartEvent.objects.filter(user=self.user).count(), 0)


class UpdateSmartEventToolTest(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="update-tool-user", password="x")
        self.other = User.objects.create_user(username="update-tool-other", password="x")
        UserSession.objects.create(user=self.user, session_key="upd-s1")
        self.now = timezone.now()
        patcher = patch.object(user_data_tool, "ENABLE_SMARTEVENT", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.event = SmartEvent.objects.create(
            user=self.user,
            event_type="EVENT",
            status=EventStatus.PENDING,
            payload={"raw": "dentist"},
            execute_at=self.now + timedelta(days=1),
        )

    def _update(self, item_id=None, user=None, **arguments):
        return call_tool(
            update_user_data,
            user_id=(user or self.user).id,
            session_id="upd-s1",
            item_id=str(self.event.id) if item_id is None else item_id,
            **arguments,
        )

    def test_reschedule_moves_the_same_event_and_creates_no_new_one(self):
        new_time = self.now + timedelta(days=3)
        result = self._update(execute_at=new_time.isoformat(), reason="push it to Friday")
        self.assertTrue(result["success"], result)
        self.assertNotIn("execute_at_ignored", result)
        self.assertEqual(SmartEvent.objects.filter(user=self.user).count(), 1)
        self.event.refresh_from_db()
        self.assertEqual(self.event.execute_at, new_time)
        self.assertEqual(self.event.status, EventStatus.PENDING)
        self.assertEqual(self.event.metadata["user_response"], "push it to Friday")
        row = UserData.objects.get(user=self.user, data_type=UserDataType.SMART_EVENT)
        self.assertEqual(row.value["execute_at"], new_time.isoformat())
        self.assertEqual(row.last_changed_by, UserDataActor.USER)

    def test_item_id_from_get_user_data_also_works(self):
        row = UserData.objects.get(user=self.user, data_type=UserDataType.SMART_EVENT)
        result = self._update(item_id=str(row.pk), status="completed", outcome="it went well")
        self.assertTrue(result["success"], result)
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, EventStatus.COMPLETED)
        self.assertEqual(self.event.outcome, "it went well")

    def test_cancel_and_remove_cancel_the_event(self):
        self.assertTrue(self._update(remove=True)["success"])
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, EventStatus.CANCELLED)

    def test_remind_at_and_mute_keep_the_plan(self):
        before = self.event.execute_at
        result = self._update(remind_at=(self.now + timedelta(hours=5)).isoformat(), reminders="off")
        self.assertTrue(result["success"], result)
        self.event.refresh_from_db()
        self.assertEqual(self.event.execute_at, before)
        self.assertEqual(self.event.status, EventStatus.PENDING)
        self.assertIn("remind_at", self.event.metadata)
        self.assertTrue(self.event.metadata["reminders_muted"])

    def test_past_time_is_reported_and_the_event_stays(self):
        before = self.event.execute_at
        result = self._update(execute_at=(self.now - timedelta(days=1)).isoformat())
        self.assertEqual(result["execute_at_ignored"], "no_valid_future_time")
        self.event.refresh_from_db()
        self.assertEqual(self.event.execute_at, before)

    def test_invalid_input_and_other_users_event_are_refused(self):
        self.assertEqual(self._update(status="done")["reason"], "invalid_status")
        self.assertEqual(self._update()["reason"], "nothing_to_update")
        self.assertEqual(
            self._update(user=self.other, status="cancelled")["reason"], "item_not_found"
        )
        self.event.refresh_from_db()
        self.assertEqual(self.event.status, EventStatus.PENDING)

    def test_entity_fact_correction_still_works(self):
        call_tool(add_user_data, user_id=self.user.id, session_id="upd-s1",
                  data_type="entity_memory", key="location.city", value="Amman")
        row = UserData.objects.get(user=self.user, data_type=UserDataType.ENTITY_MEMORY)
        result = self._update(item_id=str(row.pk), new_value="Irbid", reason="I moved")
        self.assertTrue(result["success"], result)
        memory = UserEntityMemory.objects.get(user=self.user)
        self.assertEqual(memory.entities["location"]["city"], "Irbid")


class Phase4ReminderAndExpiredTest(TestCase):
    """Reminder levels by time left, user reminder preferences, expired rows."""

    def setUp(self):
        self.user = User.objects.create_user(username="phase4-user", password="x")
        self.other = User.objects.create_user(username="phase4-other", password="x")
        self.now = timezone.now()

    def _event(self, hours, status=EventStatus.PENDING, user=None, metadata=None, session=None):
        return SmartEvent.objects.create(
            user=user or self.user,
            session=session,
            event_type="EVENT",
            status=status,
            payload={"raw": "dentist"},
            execute_at=self.now + timedelta(hours=hours),
            metadata=metadata or {},
        )

    def _load(self, mark=False, session_key=None):
        return get_pending_smart_events.func(self.user, mark_surfaced=mark, session_key=session_key)

    def _row(self, event, rows):
        return next(row for row in rows if row["id"] == str(event.id))

    def test_level_follows_the_time_left_not_a_fixed_gap(self):
        far = self._event(24 * 20)
        two_days = self._event(40)
        one_day = self._event(3)
        rows = self._load()
        self.assertIsNone(self._row(far, rows)["reminder"])
        self.assertTrue(self._row(far, rows)["already_surfaced"])
        self.assertEqual(self._row(two_days, rows)["reminder"], "2d")
        self.assertFalse(self._row(two_days, rows)["already_surfaced"])
        self.assertEqual(self._row(one_day, rows)["reminder"], "1d")

    def test_each_level_fires_once(self):
        event = self._event(30)
        self.assertEqual(self._row(event, self._load(mark=True))["reminder"], "2d")
        self.assertIsNone(self._row(event, self._load())["reminder"])

        # Time passes: the event is now inside a day and the gap is over.
        SmartEvent.objects.filter(pk=event.pk).update(execute_at=self.now + timedelta(hours=3))
        event.refresh_from_db()
        event.metadata["last_surfaced_at"] = (self.now - timedelta(hours=20)).isoformat()
        event.save(update_fields=["metadata"])
        self.assertEqual(self._row(event, self._load(mark=True))["reminder"], "1d")
        self.assertIsNone(self._row(event, self._load())["reminder"])

    def test_two_mentions_stay_apart(self):
        event = self._event(
            3,
            metadata={"last_surfaced_at": (self.now - timedelta(hours=2)).isoformat()},
        )
        self.assertIsNone(self._row(event, self._load())["reminder"])

    def test_no_reminder_in_the_session_that_created_the_event(self):
        session = UserSession.objects.create(user=self.user, session_key="creator")
        event = self._event(3, session=session)
        self.assertIsNone(self._row(event, self._load(session_key="creator"))["reminder"])
        self.assertEqual(self._row(event, self._load(session_key="later"))["reminder"], "1d")

    def test_old_notified_before_counts_as_the_two_day_level(self):
        event = self._event(40, metadata={"notified_before": True})
        self.assertIsNone(self._row(event, self._load())["reminder"])

    def test_requested_reminder_waits_for_its_time_and_does_not_move_the_event(self):
        event = self._event(24 * 5)
        later = self.now + timedelta(days=1)
        updated = EventService.update_status(event.id, remind_at=later.isoformat())
        self.assertEqual(updated.status, EventStatus.PENDING)
        self.assertEqual(updated.execute_at, event.execute_at)
        self.assertIsNone(self._row(event, self._load())["reminder"])

        meta = dict(updated.metadata)
        meta["remind_at"] = (self.now - timedelta(minutes=1)).isoformat()
        SmartEvent.objects.filter(pk=event.pk).update(metadata=meta)
        self.assertEqual(self._row(event, self._load(mark=True))["reminder"], "requested")
        self.assertIsNone(self._row(event, self._load())["reminder"])

    def test_past_remind_at_is_ignored(self):
        event = self._event(24 * 5)
        updated = EventService.update_status(
            event.id, remind_at=(self.now - timedelta(hours=1)).isoformat()
        )
        self.assertNotIn("remind_at", updated.metadata)

    def test_muting_keeps_the_plan_and_silences_reminders(self):
        event = self._event(3)
        updated = EventService.update_status(event.id, reminders="off")
        self.assertEqual(updated.status, EventStatus.PENDING)
        row = self._row(event, self._load())
        self.assertIsNone(row["reminder"])
        self.assertTrue(row["reminders_muted"])
        EventService.update_status(event.id, reminders="on")
        self.assertEqual(self._row(event, self._load())["reminder"], "1d")

    def test_moving_the_event_clears_the_reminder_flags(self):
        event = self._event(3, metadata={"notified_1d": True, "notified_2d": True})
        updated = EventService.update_status(
            event.id, "pending", execute_at=(self.now + timedelta(hours=30)).isoformat()
        )
        self.assertNotIn("notified_1d", updated.metadata)
        self.assertNotIn("notified_2d", updated.metadata)

    def test_expired_row_is_loaded_and_asked_once(self):
        event = self._event(-30, status=EventStatus.EXPIRED)
        rows = self._load(mark=True)
        row = self._row(event, rows)
        self.assertEqual(row["status"], EventStatus.EXPIRED)
        self.assertEqual(row["phase"], "after")
        self.assertFalse(row["already_surfaced"])
        self.assertTrue(self._row(event, self._load())["already_surfaced"])

    def test_reconnect_does_not_use_up_the_expired_follow_up(self):
        event = self._event(-30, status=EventStatus.EXPIRED)
        self._load(mark=False)
        self.assertFalse(self._row(event, self._load())["already_surfaced"])

    def test_expired_row_older_than_the_lookback_is_not_loaded(self):
        old = self._event(-24 * 9, status=EventStatus.EXPIRED)
        self.assertEqual([row for row in self._load() if row["id"] == str(old.id)], [])

    def test_expired_row_can_be_closed_and_is_not_reopened_by_pending(self):
        event = self._event(-30, status=EventStatus.EXPIRED)
        kept = EventService.update_status(event.id, "pending")
        self.assertEqual(kept.status, EventStatus.EXPIRED)
        done = EventService.update_status(event.id, "completed", "I went", outcome="it went well")
        self.assertEqual(done.status, EventStatus.COMPLETED)
        self.assertEqual(done.outcome, "it went well")

    def test_expired_row_given_a_new_future_time_becomes_pending(self):
        event = self._event(-30, status=EventStatus.EXPIRED)
        updated = EventService.update_status(
            event.id, "pending", execute_at=(self.now + timedelta(days=2)).isoformat()
        )
        self.assertEqual(updated.status, EventStatus.PENDING)

    def test_one_event_is_stamped_per_load_the_closest_first(self):
        near = self._event(3)
        far = self._event(40)
        rows = self._load(mark=True)
        near.refresh_from_db()
        far.refresh_from_db()
        self.assertTrue(near.metadata.get("notified_1d"))
        self.assertNotIn("notified_2d", far.metadata)
        self.assertFalse(self._row(far, rows)["already_surfaced"])

    def test_another_users_event_cannot_be_updated(self):
        event = self._event(3, user=self.other)
        self.assertIsNone(EventService.update_status(event.id, "cancelled", user=self.user))
        event.refresh_from_db()
        self.assertEqual(event.status, EventStatus.PENDING)

    def test_nightly_job_keeps_rows_and_leaves_closed_ones_alone(self):
        from aiflow.tasks.expired_event import expire_events

        past = self._event(-5)
        done = self._event(-5, status=EventStatus.COMPLETED)
        cancelled = self._event(-5, status=EventStatus.CANCELLED)
        expire_events()
        past.refresh_from_db()
        done.refresh_from_db()
        cancelled.refresh_from_db()
        self.assertEqual(past.status, EventStatus.EXPIRED)
        self.assertEqual(done.status, EventStatus.COMPLETED)
        self.assertEqual(cancelled.status, EventStatus.CANCELLED)


class Phase3AgentWiringTest(TestCase):
    TOOLS = [
        "end_session",
        "get_best_guardrail",
        "apply_guardrail",
        "search_conversation_memory",
        "fetch_game",
        "submit_game",
        "fetch_topic",
        "submit_answer",
        "record_kpi_feedback",
        "get_user_data",
        "add_user_data",
        "update_user_data",
        "record_user_data_feedback",
    ]

    def _tool_names(self, enabled):
        with patch.object(general_agent, "ENABLE_SMARTEVENT", enabled):
            agent = general_agent.GeneralAgent({
                "user_id": "1",
                "session_key": "s1",
                "last_summary": "",
                "other_summaries": "",
                "user_full_name": "",
                "user_entities": {},
                "user_kpi": "",
                "smart_events": [],
                "welcome_history": [],
                "current_session_history": [],
                "previous_session_analysis": [],
                "guardrail_taxonomy": "",
                "user_timezone": "UTC",
                "new_user": False,
                "new_session": False,
            })
        return [tool.name for tool in agent.additional_tools]

    def test_tool_list_is_the_same_with_smart_events_on_or_off(self):
        self.assertEqual(self._tool_names(True), self.TOOLS)
        self.assertEqual(self._tool_names(False), self.TOOLS)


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


class SessionSynthesisAssessmentTest(SimpleTestCase):
    def _raw_assessments(self):
        return {
            "mood": {
                "start_mood_context": "Negative/distressed",
                "start_mood_confidence": 0.9,
                "start_mood_evidence_source_quote": "rough morning",
                "end_mood_context": "Positive",
                "end_mood_confidence": 0.8,
                "end_mood_evidence_source_quote": "feels lighter",
            },
            "outcome": {
                "emotional_change": {
                    "emotional_change": "Better regulated",
                    "emotional_change_confidence": 0.9,
                    "emotional_change_source_quote": "feels lighter",
                },
                "follow_up": {},
            },
            "record": {
                "agency_gained": "More capable",
                "agency_gained_confidence": 0.9,
                "agency_gained_source_quote": "I can do this",
            },
        }

    def test_assessments_are_normalised_alongside_open_loops(self):
        result = _normalise({
            "meaningful": True,
            "open_loops": [{"key": "interview", "description": "job interview"}],
            "session_assessments": self._raw_assessments(),
        })

        self.assertEqual(len(result["open_loops"]), 1)
        self.assertEqual(result["session_assessments"]["mood"]["end_mood_context"], "Positive")
        self.assertEqual(
            result["session_assessments"]["outcome"]["emotional_change"]["emotional_change"],
            "Better regulated",
        )
        self.assertEqual(
            result["session_assessments"]["record"]["agency_gained"],
            "More capable",
        )
        self.assertEqual(
            result["session_assessments"]["outcome"]["follow_up"]["coping_readiness"],
            "Insufficient information",
        )

    def test_missing_assessment_section_does_not_discard_other_results(self):
        assessments = self._raw_assessments()
        assessments.pop("outcome")

        result = _normalise({
            "meaningful": True,
            "session_assessments": assessments,
        })["session_assessments"]

        self.assertEqual(result["mood"]["end_mood_context"], "Positive")
        self.assertEqual(result["outcome"]["emotional_change"]["emotional_change"],
                         "Insufficient information")
        self.assertEqual(result["record"]["agency_gained"], "More capable")

    def test_assessments_are_returned_by_the_same_model_call(self):
        client = MagicMock()
        payload = {
            "meaningful": True,
            "open_loops": [],
            "session_assessments": self._raw_assessments(),
        }
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))]
        )
        synthesis = object.__new__(SessionSynthesis)
        synthesis.client = client
        synthesis.model = "test-model"

        with patch(
            "aiflow.workflow.agents.base.session_synthesis.save_response_token_usage"
        ):
            result = synthesis.synthesize("User: transcript", [], "2026-11-27")

        self.assertIsNotNone(result)
        self.assertIn("session_assessments", result)
        self.assertEqual(client.chat.completions.create.call_count, 1)


class SessionSynthesisAssessmentPersistenceTest(TestCase):
    def test_combined_assessments_are_saved_to_existing_session_fields(self):
        user = User.objects.create_user(username="synthesis-user", password="x")
        session = UserSession.objects.create(user=user, session_key="synthesis-session")
        normalized = _normalise({
            "meaningful": True,
            "session_assessments": SessionSynthesisAssessmentTest()._raw_assessments(),
        })["session_assessments"]
        from aiflow.tasks.session_close import save_session_assessments

        self.assertTrue(save_session_assessments(session, {"session_assessments": normalized}))
        session.refresh_from_db()
        self.assertEqual(session.last_session_mood["end_mood_context"], "Positive")
        self.assertEqual(session.session_emotional_change["emotional_change"], "Better regulated")
        self.assertIn("decision_action_readiness", session.session_follow_up)
        self.assertEqual(session.session_record["agency_gained"], "More capable")
