import hashlib
import json
import uuid
from datetime import timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from aiflow.models import (
    EventStatus,
    History,
    SessionStatus,
    SessionTopic,
    SmartEvent,
    UserModelData,
    UserModelDataType,
    UserProfile,
    UserSession,
)
from aiflow.text_limits import SESSION_SUMMARY_MAX_LENGTH, clip_stored_text


User = get_user_model()
_FIXTURE_SOURCE = "realtime_json_test_fixture"
_FIXTURE_NAMESPACE = uuid.UUID("aa4ef7d8-147e-4b16-bffb-4f8f1d4a601e")
_KPI_DIMENSIONS = (
    "bilateral_brain_functioning",
    "integrative_reasoning",
    "grounded_mindset",
    "evolving_awareness",
)


def _flatten_entities(values, prefix=""):
    flattened = {}
    for key, value in values.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict) and value and "value" not in value:
            flattened.update(_flatten_entities(value, path))
        else:
            flattened[path] = value.get("value") if (
                isinstance(value, dict) and "value" in value
            ) else value
    return flattened


def _fixture_key(user_id, source_session_key, label):
    seed = f"{user_id}:{source_session_key}:{label}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
    return f"test_{digest}"


def _kpi_fixture():
    data = {
        "neuroplasticity_score": {"status": "developing", "score": 55},
    }
    for dimension in _KPI_DIMENSIONS:
        data[dimension] = {
            "status": {
                "bilateral_brain_functioning": "bilateral_functioning",
                "integrative_reasoning": "rational_dominant",
                "grounded_mindset": "grounded",
                "evolving_awareness": "low_self_awareness",
            }[dimension],
            "inDesiredRange": dimension in {
                "bilateral_brain_functioning",
                "grounded_mindset",
            },
        }
    return data


class Command(BaseCommand):
    help = (
        "Load a realtime model-data JSON snapshot as test data for one user. "
        "Use --fill-empty to add dummy values for empty sections."
    )

    def add_arguments(self, parser):
        parser.add_argument("--file", required=True, help="Path to the model-data JSON file.")
        parser.add_argument("--user-id", required=True, type=int, help="Target Django user ID.")
        parser.add_argument(
            "--fill-empty",
            action="store_true",
            help="Add sample entity, mind-state, KPI, event, topic, and history data "
            "when the matching JSON sections are empty.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate the file and show a summary without writing to the database.",
        )

    def handle(self, *args, **options):
        file_path = Path(options["file"]).expanduser()
        try:
            with file_path.open(encoding="utf-8") as fixture_file:
                payload = json.load(fixture_file)
        except OSError as exc:
            raise CommandError(f"Cannot read JSON file {file_path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise CommandError(
                f"Invalid JSON in {file_path} at line {exc.lineno}, column {exc.colno}."
            ) from exc

        if not isinstance(payload, dict):
            raise CommandError("The JSON root must be an object.")

        user = User.objects.filter(pk=options["user_id"]).first()
        if user is None:
            raise CommandError(f"Target user {options['user_id']} does not exist.")

        source_session_key = str(payload.get("session_key") or file_path.stem)
        if len(source_session_key) > 200:
            source_session_key = source_session_key[:200]

        data = self._normalize_data(payload, options["fill_empty"])
        if len(str(data["timezone"])) > 64:
            raise CommandError("user_timezone must be at most 64 characters.")
        if any(len(path) > 512 for path in _flatten_entities(data["user_entities"])):
            raise CommandError("Entity paths must be at most 512 characters.")
        counts = {
            "entity facts": len(_flatten_entities(data["user_entities"])),
            "smart events": len(data["smart_events"]),
            "historical summaries": len(data["summaries"]),
            "conversation turns": len(data["current_session_history"]),
            "topic patterns": len(data["previous_session_analysis"]),
        }
        summary = ", ".join(f"{count} {label}" for label, count in counts.items())
        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    f"Validated fixture for user {user.pk} ({user.get_username()}): {summary}. "
                    "No database changes made."
                )
            )
            return

        with transaction.atomic():
            session = self._write_fixture(user, source_session_key, data)

        self.stdout.write(
            self.style.SUCCESS(
                f"Loaded test data for user {user.pk} ({user.get_username()}) "
                f"into session {session.session_key}: {summary}."
            )
        )

    def _normalize_data(self, payload, fill_empty):
        user_entities = payload.get("user_entities")
        if not isinstance(user_entities, dict):
            user_entities = {}
        mind_state = payload.get("mind_state")
        if not isinstance(mind_state, dict):
            mind_state = {}
        trait_focus_data = payload.get("trait_focus_data")
        if not isinstance(trait_focus_data, dict):
            trait_focus_data = {}
        trait_focus = trait_focus_data.get("trait_focus")
        if not isinstance(trait_focus, list):
            trait_focus = []
        smart_events = payload.get("smart_events")
        if not isinstance(smart_events, list):
            smart_events = []
        current_history = payload.get("current_session_history")
        if not isinstance(current_history, list):
            current_history = []
        previous_topics = payload.get("previous_session_analysis")
        if not isinstance(previous_topics, list):
            previous_topics = []
        summaries = []
        if payload.get("last_summary"):
            summaries.append(str(payload["last_summary"]))
        other_summaries = payload.get("other_summaries")
        if isinstance(other_summaries, list):
            summaries.extend(str(value) for value in other_summaries if value)
        welcome_history = payload.get("welcome_history")
        if not isinstance(welcome_history, list):
            welcome_history = []

        if fill_empty:
            user_entities = user_entities or {
                "professional": {"job": "Product designer"},
                "personal": {"interests": "walking, learning languages"},
            }
            mind_state = mind_state or {
                "user_mind_state": "pragmatic",
                "user_mind_evidence": "Dummy test fixture mind-state.",
            }
            trait_focus = trait_focus or ["consistency", "self_reflection"]
            current_history = current_history or [{
                "user_text": "I want to build a steadier evening routine.",
                "assistant_text": "What would make that routine easy to repeat?",
                "agent_name": "GeneralAgent",
            }]
            previous_topics = previous_topics or [{
                "topic_id": "work_goals_challenges",
                "label": "Work goals & challenges",
                "count": 2,
                "feeling": "positive",
                "last_outcome": "Made progress on one small goal.",
            }]
            summaries = summaries or ["Dummy summary for realtime prompt testing."]
            smart_events = smart_events or [{
                "event_type": "TASK",
                "status": EventStatus.PENDING,
                "execute_at": (timezone.now() + timedelta(hours=1)).isoformat(),
                "priority": 3,
                "payload": {"raw": "Review the evening routine"},
                "outcome": None,
                "recurrence_key": "evening_routine",
            }]

        kpi_result = payload.get("kpi_result")
        if not isinstance(kpi_result, dict):
            kpi_result = _kpi_fixture() if fill_empty and payload.get("user_kpi") else None

        return {
            "user_entities": user_entities,
            "mind_state": mind_state,
            "trait_focus": trait_focus,
            "smart_events": smart_events,
            "current_session_history": current_history,
            "previous_session_analysis": previous_topics,
            "summaries": summaries,
            "welcome_history": welcome_history,
            "kpi_result": kpi_result,
            "timezone": payload.get("user_timezone"),
            "source_session_key": payload.get("session_key") or "fixture",
        }

    def _write_fixture(self, user, source_session_key, data):
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile_fields = []
        if data["timezone"]:
            profile.timezone = data["timezone"]
            profile_fields.append("timezone")
        if data["trait_focus"]:
            profile.trait_focus = data["trait_focus"]
            profile_fields.append("trait_focus")
        if profile_fields:
            profile.save(update_fields=profile_fields)

        for path, value in _flatten_entities(data["user_entities"]).items():
            UserModelData.objects.update_or_create(
                user=user,
                data_type=UserModelDataType.ENTITY_MEMORY,
                slot_key=path,
                defaults={
                    "data": {"value": value},
                    "confidence": 1.0,
                    "approved": False,
                    "source": _FIXTURE_SOURCE,
                    "metadata": {"fixture": True},
                },
            )

        state = data["mind_state"]
        state_value = state.get("state") or state.get("user_mind_state")
        evidence = state.get("evidence") or state.get("user_mind_evidence")
        if state_value or evidence:
            UserModelData.objects.update_or_create(
                user=user,
                data_type=UserModelDataType.MIND_STATE,
                slot_key="current",
                defaults={
                    "data": {
                        "state": state_value or "natural",
                        "evidence": evidence or "Dummy test fixture mind-state.",
                        "history": [],
                    },
                    "metadata": {"fixture": True},
                    "source": _FIXTURE_SOURCE,
                },
            )

        if data["kpi_result"]:
            UserModelData.objects.update_or_create(
                user=user,
                data_type=UserModelDataType.KPI_RESULT,
                slot_key="zzzz_test_fixture_kpi",
                defaults={
                    "data": data["kpi_result"],
                    "metadata": {"fixture": True},
                    "source": _FIXTURE_SOURCE,
                },
            )

        current_key = _fixture_key(user.pk, source_session_key, "current")
        session, _ = UserSession.objects.update_or_create(
            session_key=current_key,
            defaults={
                "user": user,
                "status": SessionStatus.ACTIVE,
                "realtime_model": "gpt-realtime-2",
                "session_summary": "",
            },
        )
        History.objects.filter(session=session, user=user).delete()
        for turn in data["current_session_history"]:
            if not isinstance(turn, dict):
                continue
            History.objects.create(
                user=user,
                session=session,
                user_text=str(turn.get("user_text") or ""),
                assistant_text=str(turn.get("assistant_text") or ""),
                agent_name=turn.get("agent_name") or "GeneralAgent",
            )

        self._write_summaries_and_welcome(user, source_session_key, data)
        self._write_topics(user, source_session_key, data["previous_session_analysis"])
        self._write_smart_events(user, session, data["smart_events"], source_session_key)
        return session

    def _write_summaries_and_welcome(self, user, source_session_key, data):
        summaries = data["summaries"]
        welcome_history = data["welcome_history"]
        newest_created_at = timezone.now()
        for index, summary in enumerate(reversed(summaries)):
            original_index = len(summaries) - index - 1
            key = _fixture_key(user.pk, source_session_key, f"summary-{original_index}")
            summary_session, _ = UserSession.objects.update_or_create(
                session_key=key,
                defaults={
                    "user": user,
                    "status": SessionStatus.INACTIVE,
                    "session_summary": clip_stored_text(
                        summary, SESSION_SUMMARY_MAX_LENGTH
                    ),
                },
            )
            UserSession.objects.filter(pk=summary_session.pk).update(
                created_at=newest_created_at - timedelta(minutes=original_index + 1)
            )
            History.objects.filter(session=summary_session, user=user).delete()
            welcome_index = original_index
            welcome_text = (
                welcome_history[welcome_index]
                if welcome_index < len(welcome_history)
                else ""
            )
            if welcome_text:
                History.objects.create(
                    user=user,
                    session=summary_session,
                    user_text="",
                    assistant_text=str(welcome_text),
                    agent_name="GeneralAgent",
                )

    def _write_topics(self, user, source_session_key, topics):
        for topic_index, topic in enumerate(topics):
            if not isinstance(topic, dict):
                continue
            topic_id = str(topic.get("topic_id") or f"test_topic_{topic_index}")
            try:
                repeat_count = max(1, min(int(topic.get("count", 1)), 10))
            except (TypeError, ValueError):
                repeat_count = 1
            for occurrence in range(repeat_count):
                key = _fixture_key(
                    user.pk,
                    source_session_key,
                    f"topic-{topic_index}-{occurrence}",
                )
                topic_session, _ = UserSession.objects.update_or_create(
                    session_key=key,
                    defaults={
                        "user": user,
                        "status": SessionStatus.FINISHED,
                        "session_summary": "",
                    },
                )
                SessionTopic.objects.update_or_create(
                    session=topic_session,
                    topic_id=topic_id,
                    subtopic_id="",
                    defaults={
                        "grouping": "other",
                        "confidence": 0.9,
                        "is_primary": True,
                        "taxonomy_version": "test-fixture",
                        "feeling": str(topic.get("feeling") or "")[:16],
                        "outcome_note": str(topic.get("last_outcome") or ""),
                    },
                )

    def _write_smart_events(self, user, session, events, source_session_key):
        now = timezone.now()
        for index, event in enumerate(events):
            if not isinstance(event, dict):
                continue
            status = event.get("status") or EventStatus.PENDING
            valid_statuses = {choice for choice, _ in EventStatus.choices}
            if not isinstance(status, str) or status not in valid_statuses:
                status = EventStatus.PENDING
            execute_at = parse_datetime(str(event.get("execute_at") or ""))
            if execute_at is not None and timezone.is_naive(execute_at):
                execute_at = timezone.make_aware(execute_at)
            if execute_at is None:
                execute_at = now + timedelta(hours=index + 1)
            elif (
                status == EventStatus.PENDING
                and execute_at < now - timedelta(hours=24)
            ):
                execute_at = now + timedelta(hours=index + 1)

            event_id = uuid.uuid5(
                _FIXTURE_NAMESPACE,
                f"{user.pk}:{source_session_key}:event:{index}",
            )
            defaults = {
                "user": user,
                "session": session,
                "event_type": str(event.get("event_type") or "TASK")[:120],
                "status": status,
                "execute_at": execute_at,
                "priority": self._priority(event.get("priority", 5)),
                "payload": event.get("payload")
                if isinstance(event.get("payload"), dict)
                else {"raw": str(event.get("payload") or "Test event")},
                "outcome": event.get("outcome"),
                "recurrence_key": (
                    str(event["recurrence_key"])[:80]
                    if event.get("recurrence_key")
                    else None
                ),
                "metadata": {"fixture": True},
            }
            legacy_user_model_id = self._required_legacy_user_model_id(user.pk)
            if legacy_user_model_id is None:
                SmartEvent.objects.update_or_create(
                    id=event_id,
                    defaults=defaults,
                )
            else:
                self._upsert_smart_event_with_legacy_column(
                    event_id,
                    defaults,
                    legacy_user_model_id,
                )

    @staticmethod
    def _required_legacy_user_model_id(user_id):
        table = SmartEvent._meta.db_table
        with connection.cursor() as cursor:
            columns = connection.introspection.get_table_description(cursor, table)
            legacy_column = next(
                (column for column in columns if column.name == "user_model_id"),
                None,
            )
            if legacy_column is None or legacy_column.null_ok:
                return None

            constraints = connection.introspection.get_constraints(cursor, table)
            relation = next(
                (
                    details["foreign_key"]
                    for details in constraints.values()
                    if "user_model_id" in details.get("columns", [])
                    and details.get("foreign_key")
                ),
                None,
            )
            if relation is None:
                raise CommandError(
                    "The database requires SmartEvent.user_model_id, but Django's "
                    "SmartEvent model does not define it and no foreign-key target "
                    "could be identified. Bring the database schema in sync with "
                    "the current model before importing smart events."
                )

            target_table, target_column = relation
            target_columns = {
                column.name
                for column in connection.introspection.get_table_description(
                    cursor, target_table
                )
            }
            if "user_id" not in target_columns:
                raise CommandError(
                    f"The legacy SmartEvent.user_model_id relation targets "
                    f"{target_table}, which has no user_id column. The fixture "
                    f"loader cannot safely associate it with user {user_id}."
                )
            cursor.execute(
                f"SELECT {connection.ops.quote_name(target_column)} "
                f"FROM {connection.ops.quote_name(target_table)} "
                f"WHERE {connection.ops.quote_name('user_id')} = %s "
                f"ORDER BY {connection.ops.quote_name(target_column)} LIMIT 1",
                [user_id],
            )
            row = cursor.fetchone()
            if row is None:
                raise CommandError(
                    "The database requires SmartEvent.user_model_id, but no "
                    "matching legacy model row exists for user "
                    f"{user_id}. Create/migrate that row or bring the database "
                    "schema in sync with the current SmartEvent model."
                )
            return row[0]

    @staticmethod
    def _upsert_smart_event_with_legacy_column(
        event_id, defaults, legacy_user_model_id
    ):
        existing = SmartEvent.objects.filter(pk=event_id)
        if existing.exists():
            existing.update(**defaults)
            return

        instance = SmartEvent(id=event_id, **defaults)
        instance.created_at = timezone.now()
        instance.updated_at = instance.created_at
        columns = []
        values = []
        for field in SmartEvent._meta.local_concrete_fields:
            columns.append(field.column)
            value = field.value_from_object(instance)
            values.append(field.get_db_prep_save(value, connection))

        columns.append("user_model_id")
        values.append(legacy_user_model_id)
        quoted_columns = ", ".join(
            connection.ops.quote_name(column) for column in columns
        )
        placeholders = ", ".join(["%s"] * len(values))
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {connection.ops.quote_name(SmartEvent._meta.db_table)} "
                f"({quoted_columns}) VALUES ({placeholders})",
                values,
            )

    @staticmethod
    def _priority(value):
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise CommandError("smart event priority must be an integer.") from exc
