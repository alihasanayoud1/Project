import json
import logging

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils.dateparse import parse_datetime

from aiflow.models import (
    SmartEvent,
    UserModelData,
    UserModelDataType,
)

logger = logging.getLogger(__name__)
User = get_user_model()


def _json_value(value, default):
    if value is None:
        return default
    if isinstance(value, str):
        return json.loads(value)
    return value


def _table_and_columns(cursor, table):
    tables = set(connection.introspection.table_names(cursor))
    if table not in tables:
        return False, set()
    columns = {
        column.name
        for column in connection.introspection.get_table_description(cursor, table)
    }
    return True, columns


def _fetch_dicts(cursor, table, columns):
    selected = ", ".join(connection.ops.quote_name(column) for column in columns)
    cursor.execute(
        f"SELECT {selected} FROM {connection.ops.quote_name(table)}"
    )
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _flatten_entities(entities, prefix=""):
    flattened = {}
    for key, value in (entities or {}).items():
        slot_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict) and value:
            flattened.update(_flatten_entities(value, slot_key))
        else:
            flattened[slot_key] = value
    return flattened


class Command(BaseCommand):
    help = (
        "Backfill legacy user data into UserModelData. Pass --drop-legacy only "
        "after reviewing a successful backfill."
    )

    def add_arguments(self, parser):
        parser.add_argument("--user-id", type=int, help="Backfill one user ID.")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report the rows that would be written without changing data.",
        )
        parser.add_argument(
            "--drop-legacy",
            action="store_true",
            help="After backfilling, remove legacy user-data columns and tables.",
        )

    def handle(self, *args, **options):
        if options["drop_legacy"] and connection.vendor != "postgresql":
            raise CommandError(
                "--drop-legacy currently requires PostgreSQL; legacy data was not changed."
            )

        user_id = options["user_id"]
        dry_run = options["dry_run"]
        if options["drop_legacy"] and user_id is not None:
            raise CommandError(
                "--drop-legacy cannot be combined with --user-id because cleanup "
                "would otherwise remove data for users not included in the backfill."
            )
        users = User.objects.order_by("pk")
        if user_id is not None:
            users = users.filter(pk=user_id)
            if not users.exists():
                raise CommandError(f"User {user_id} does not exist.")

        model_data_table = UserModelData._meta.db_table
        profile_table = "aiflow_userprofile"
        entity_table = "aiflow_userentitymemory"
        entity_entry_table = "aiflow_userentitymemoryentry"
        goal_table = "aiflow_usergoalchallenge"
        kpi_table = "aiflow_kpiresult"
        feedback_table = "aiflow_kpifeedback"

        totals = {"rows_backfilled": 0, "legacy_tables_dropped": 0}
        with transaction.atomic():
            with connection.cursor() as cursor:
                model_data_exists, _ = _table_and_columns(cursor, model_data_table)
                if not model_data_exists:
                    raise CommandError(
                        "UserModelData table is missing. Run "
                        "`python manage.py migrate --run-syncdb` before backfilling."
                    )
                missing_entity_fields = self._missing_entity_metadata_fields(cursor)
                if missing_entity_fields and not dry_run:
                    self._add_entity_metadata_columns(
                        cursor,
                        missing_entity_fields,
                    )

                profile_exists, profile_columns = _table_and_columns(
                    cursor, profile_table
                )
                entity_exists, entity_columns = _table_and_columns(
                    cursor, entity_table
                )
                entity_entries_exist, entity_entry_columns = _table_and_columns(
                    cursor, entity_entry_table
                )
                goals_exist, goal_columns = _table_and_columns(cursor, goal_table)
                kpi_exists, kpi_columns = _table_and_columns(cursor, kpi_table)

                profiles = []
                if profile_exists:
                    profile_fields = [
                        field
                        for field in (
                            "user_id",
                            "user_mind_state",
                            "user_mind_evidence",
                            "user_mind_history",
                            "goal_challenges",
                            "goal_challenges_updated_at",
                        )
                        if field in profile_columns
                    ]
                    if "user_id" in profile_fields:
                        profiles = _fetch_dicts(
                            cursor, profile_table, profile_fields
                        )

                memories = []
                if entity_exists and {"user_id", "entities"} <= entity_columns:
                    memories = _fetch_dicts(
                        cursor,
                        entity_table,
                        [
                            field
                            for field in ("user_id", "entities", "updated_at")
                            if field in entity_columns
                        ],
                    )

                entity_entries = []
                if entity_entries_exist and {
                    "user_id",
                    "entity_key",
                    "entity_value",
                } <= entity_entry_columns:
                    entity_entries = _fetch_dicts(
                        cursor,
                        entity_entry_table,
                        [
                            field
                            for field in (
                                "user_id",
                                "entity_key",
                                "entity_value",
                                "updated_at",
                            )
                            if field in entity_entry_columns
                        ],
                    )

                goal_rows = []
                if goals_exist and profile_exists and "profile_id" in goal_columns:
                    goal_fields = [
                        field
                        for field in ("category", "position", "data", "updated_at")
                        if field in goal_columns
                    ]
                    if "data" in goal_fields:
                        select_fields = [
                            f"goals.{connection.ops.quote_name(field)}"
                            for field in goal_fields
                        ]
                        cursor.execute(
                            f"SELECT profiles.user_id, goals.id, "
                            f"{', '.join(select_fields)} "
                            f"FROM {connection.ops.quote_name(goal_table)} AS goals "
                            f"JOIN {connection.ops.quote_name(profile_table)} AS profiles "
                            f"ON profiles.id = goals.profile_id"
                        )
                        names = [column[0] for column in cursor.description]
                        goal_rows = [
                            dict(zip(names, row)) for row in cursor.fetchall()
                        ]

                kpi_results = []
                if kpi_exists and {"id", "user_id", "calculation_date"} <= kpi_columns:
                    kpi_results = _fetch_dicts(
                        cursor,
                        kpi_table,
                        [
                            field
                            for field in (
                                "id",
                                "user_id",
                                "calculation_date",
                                "bilateral_brain_functioning",
                                "integrative_reasoning",
                                "grounded_mindset",
                                "evolving_awareness",
                                "movement_rest",
                                "neuroplasticity_score",
                                "created_at",
                                "updated_at",
                            )
                            if field in kpi_columns
                        ],
                    )

                allowed_user_ids = set(users.values_list("pk", flat=True))
                entries = []
                smart_events = SmartEvent.objects.filter(user_id__in=allowed_user_ids)
                for event in smart_events.select_related("session").iterator():
                    entries.append(
                        (
                            event.user_id,
                            UserModelDataType.SMART_EVENT,
                            str(event.pk),
                            {
                                "event_type": event.event_type,
                                "status": event.status,
                                "execute_at": (
                                    event.execute_at.isoformat()
                                    if event.execute_at
                                    else None
                                ),
                                "priority": event.priority,
                                "payload": event.payload or {},
                                "outcome": event.outcome,
                                "recurrence_key": event.recurrence_key,
                                "session_key": (
                                    event.session.session_key
                                    if event.session_id
                                    else None
                                ),
                            },
                            {
                                "created_at": (
                                    event.created_at.isoformat()
                                    if event.created_at
                                    else None
                                ),
                                "updated_at": (
                                    event.updated_at.isoformat()
                                    if event.updated_at
                                    else None
                                ),
                            },
                        )
                    )
                for profile in profiles:
                    owner_id = profile["user_id"]
                    if owner_id not in allowed_user_ids:
                        continue
                    mind_data = {
                        "state": profile.get("user_mind_state"),
                        "evidence": profile.get("user_mind_evidence"),
                        "history": _json_value(
                            profile.get("user_mind_history"), []
                        ),
                    }
                    if any(
                        (mind_data["state"], mind_data["evidence"], mind_data["history"])
                    ):
                        entries.append(
                            (
                                owner_id,
                                UserModelDataType.MIND_STATE,
                                "current",
                                mind_data,
                                {},
                            )
                        )

                    if "goal_challenges" in profile:
                        goals = _json_value(profile["goal_challenges"], {})
                        if goals:
                            updated_at = profile.get("goal_challenges_updated_at")
                            entries.append(
                                (
                                    owner_id,
                                    UserModelDataType.GOAL_CHALLENGE,
                                    "current",
                                    goals,
                                    {
                                        "updated_at": (
                                            updated_at.isoformat() if updated_at else None
                                        )
                                    },
                                )
                            )

                for memory in memories:
                    owner_id = memory["user_id"]
                    if owner_id not in allowed_user_ids:
                        continue
                    entities = _json_value(memory["entities"], {})
                    if not isinstance(entities, dict):
                        raise CommandError(
                            f"Expected entity-memory JSON object for user {owner_id}."
                        )
                    updated_at = memory.get("updated_at")
                    for entity_key, entity_value in entities.items():
                        for slot_key, value in _flatten_entities(
                            {entity_key: entity_value}
                        ).items():
                            entries.append(
                                (
                                    owner_id,
                                    UserModelDataType.ENTITY_MEMORY,
                                    slot_key,
                                    {"value": value},
                                    {
                                        "updated_at": (
                                            updated_at.isoformat()
                                            if updated_at
                                            else None
                                        ),
                                        "source": "legacy_entity_memory",
                                    },
                                )
                            )

                for entity in entity_entries:
                    owner_id = entity["user_id"]
                    if owner_id not in allowed_user_ids:
                        continue
                    updated_at = entity.get("updated_at")
                    entity_value = _json_value(entity["entity_value"], None)
                    for slot_key, value in _flatten_entities(
                        {str(entity["entity_key"]): entity_value}
                    ).items():
                        entries.append(
                            (
                                owner_id,
                                UserModelDataType.ENTITY_MEMORY,
                                slot_key,
                                {"value": value},
                                {
                                    "updated_at": (
                                        updated_at.isoformat()
                                        if updated_at
                                        else None
                                    ),
                                    "source": "legacy_entity_memory_entry",
                                },
                            )
                        )

                legacy_parent_rows = []
                for existing in UserModelData.objects.filter(
                    user_id__in=allowed_user_ids,
                    data_type=UserModelDataType.ENTITY_MEMORY,
                ).only(
                    "id",
                    "user_id",
                    "slot_key",
                    "data",
                    "updated_at",
                ).iterator():
                    raw_value = (existing.data or {}).get("value")
                    if "." in existing.slot_key or not isinstance(raw_value, dict):
                        continue
                    details = {
                        "confidence": (
                            existing.confidence
                            if "confidence" not in missing_entity_fields
                            else None
                        ),
                        "approved": (
                            existing.approved
                            if "approved" not in missing_entity_fields
                            else None
                        ),
                        "source": (
                            existing.source
                            if "source" not in missing_entity_fields
                            else None
                        ) or "legacy_unified_entity",
                        "updated_at": existing.updated_at.isoformat(),
                    }
                    for slot_key, value in _flatten_entities(
                        {existing.slot_key: raw_value}
                    ).items():
                        entries.append(
                            (
                                existing.user_id,
                                UserModelDataType.ENTITY_MEMORY,
                                slot_key,
                                {"value": value},
                                details,
                            )
                        )
                    legacy_parent_rows.append(existing)

                for goal in goal_rows:
                    owner_id = goal["user_id"]
                    if owner_id not in allowed_user_ids:
                        continue
                    updated_at = goal.get("updated_at")
                    entries.append(
                        (
                            owner_id,
                            UserModelDataType.GOAL_CHALLENGE,
                            str(goal["id"]),
                            {
                                "category": goal.get("category"),
                                "position": goal.get("position"),
                                "data": _json_value(goal.get("data"), {}),
                            },
                            {
                                "updated_at": (
                                    updated_at.isoformat() if updated_at else None
                                )
                            },
                        )
                    )

                kpi_fields = (
                    "bilateral_brain_functioning",
                    "integrative_reasoning",
                    "grounded_mindset",
                    "evolving_awareness",
                    "movement_rest",
                    "neuroplasticity_score",
                )
                for result in kpi_results:
                    owner_id = result["user_id"]
                    if owner_id not in allowed_user_ids:
                        continue
                    calculation_date = result["calculation_date"]
                    date_key = calculation_date.isoformat()
                    entries.append(
                        (
                            owner_id,
                            UserModelDataType.KPI_RESULT,
                            date_key,
                            {
                                field: _json_value(result.get(field), {})
                                for field in kpi_fields
                            },
                            {
                                "calculation_date": date_key,
                                "legacy_id": result["id"],
                                "created_at": (
                                    result["created_at"].isoformat()
                                    if result.get("created_at")
                                    else None
                                ),
                                "updated_at": (
                                    result["updated_at"].isoformat()
                                    if result.get("updated_at")
                                    else None
                                ),
                            },
                        )
                    )

                totals["rows_backfilled"] = len(entries)
                if not dry_run:
                    for owner_id, data_type, slot_key, data, metadata in entries:
                        defaults = {"data": data, "metadata": metadata}
                        if data_type == UserModelDataType.ENTITY_MEMORY:
                            for field_name in ("confidence", "approved", "source"):
                                if field_name in metadata:
                                    defaults[field_name] = metadata[field_name]
                        UserModelData.objects.update_or_create(
                            user_id=owner_id,
                            data_type=data_type,
                            slot_key=slot_key,
                            defaults=defaults,
                        )
                        if (
                            data_type == UserModelDataType.ENTITY_MEMORY
                            and metadata.get("updated_at")
                        ):
                            modified_at = parse_datetime(metadata["updated_at"])
                            if modified_at is not None:
                                UserModelData.objects.filter(
                                    user_id=owner_id,
                                    data_type=data_type,
                                    slot_key=slot_key,
                                ).update(updated_at=modified_at)
                    if not dry_run:
                        for existing in legacy_parent_rows:
                            existing.delete()

                    if options["drop_legacy"]:
                        totals["legacy_tables_dropped"] = self._drop_legacy_schema(
                            cursor,
                            profile_table,
                            profile_exists,
                            profile_columns,
                            entity_table,
                            entity_exists,
                            entity_entry_table,
                            entity_entries_exist,
                            goal_table,
                            goals_exist,
                            kpi_table,
                            kpi_exists,
                            feedback_table,
                        )

        action = "Would backfill" if dry_run else "Backfilled"
        summary = ", ".join(f"{key}={value}" for key, value in totals.items())
        self.stdout.write(self.style.SUCCESS(f"{action}: {summary}"))
        logger.info("%s unified user data: %s", action, summary)

    def _missing_entity_metadata_fields(self, cursor):
        table = UserModelData._meta.db_table
        _, columns = _table_and_columns(cursor, table)
        return [
            UserModelData._meta.get_field(field_name)
            for field_name in ("confidence", "approved", "source")
            if UserModelData._meta.get_field(field_name).column not in columns
        ]

    def _add_entity_metadata_columns(self, cursor, fields):
        table = UserModelData._meta.db_table
        for field in fields:
            cursor.execute(
                f"ALTER TABLE {connection.ops.quote_name(table)} "
                f"ADD COLUMN {connection.ops.quote_name(field.column)} "
                f"{field.db_type(connection)}"
            )

    def _drop_legacy_schema(
        self,
        cursor,
        profile_table,
        profile_exists,
        profile_columns,
        entity_table,
        entity_exists,
        entity_entry_table,
        entity_entries_exist,
        goal_table,
        goals_exist,
        kpi_table,
        kpi_exists,
        feedback_table,
    ):
        quote = connection.ops.quote_name
        dropped = 0

        feedback_exists, feedback_columns = _table_and_columns(cursor, feedback_table)
        if feedback_exists and "kpi_result_id" in feedback_columns:
            if "kpi_calculation_date" not in feedback_columns:
                cursor.execute(
                    f"ALTER TABLE {quote(feedback_table)} "
                    f"ADD COLUMN {quote('kpi_calculation_date')} date NULL"
                )
            if kpi_exists:
                cursor.execute(
                    f"UPDATE {quote(feedback_table)} AS feedback "
                    f"SET {quote('kpi_calculation_date')} = result.{quote('calculation_date')} "
                    f"FROM {quote(kpi_table)} AS result "
                    f"WHERE feedback.{quote('kpi_result_id')} = result.{quote('id')} "
                    f"AND feedback.{quote('kpi_calculation_date')} IS NULL"
                )

            with connection.cursor() as inspect_cursor:
                constraints = connection.introspection.get_constraints(
                    inspect_cursor, feedback_table
                )
            for name, details in constraints.items():
                if "kpi_result_id" in details.get("columns", ()) and details.get(
                    "foreign_key"
                ):
                    cursor.execute(
                        f"ALTER TABLE {quote(feedback_table)} "
                        f"DROP CONSTRAINT {quote(name)}"
                    )
            cursor.execute(
                f"ALTER TABLE {quote(feedback_table)} "
                f"DROP COLUMN {quote('kpi_result_id')}"
            )

        if profile_exists:
            for column in (
                "user_mind_state",
                "user_mind_evidence",
                "user_mind_history",
                "goal_challenges",
                "goal_challenges_updated_at",
            ):
                if column in profile_columns:
                    cursor.execute(
                        f"ALTER TABLE {quote(profile_table)} "
                        f"DROP COLUMN {quote(column)}"
                    )

        for table, exists in (
            (entity_table, entity_exists),
            (entity_entry_table, entity_entries_exist),
            (goal_table, goals_exist),
            (kpi_table, kpi_exists),
        ):
            if exists:
                cursor.execute(f"DROP TABLE {quote(table)}")
                dropped += 1
        return dropped
