"""Unified user data (UserData): mirror, version history, user edits, feedback.

The source tables stay the source of truth for their own pipelines:
UserEntityMemory, KpiResult, UserProfile.goal_challenges and SmartEvent.
Signals call the sync_* functions after every save, so UserData always holds
the current value and UserDataVersion keeps every previous one.

A user edit is written to the source table inside user_data_change(), so the
sync that follows attributes the new version to the user instead of the system.
"""

import contextvars
import json
import logging
from contextlib import contextmanager

from django.db import IntegrityError, transaction
from django.utils import timezone

from aiflow.models import (
    EvidenceStatus,
    KpiResult,
    SmartEvent,
    UserData,
    UserDataActor,
    UserDataChangeType,
    UserDataFeedback,
    UserDataFeedbackChannel,
    UserDataFeedbackStatus,
    UserDataFeedbackType,
    UserDataSource,
    UserDataType,
    UserDataVersion,
    UserEntityMemory,
    UserModelLayer,
    UserProfile,
    UserSession,
)
from aiflow.workflow import entity_schema

logger = logging.getLogger(__name__)

KPI_FIELDS = (
    "bilateral_brain_functioning",
    "integrative_reasoning",
    "grounded_mindset",
    "evolving_awareness",
    "movement_rest",
    "neuroplasticity_score",
)

# Only facts the user owns can be edited. KPIs and goals/challenges are
# computed by the system and smart events are only added (add_user_data_item),
# so the user gives feedback on those instead.
EDITABLE_TYPES = {UserDataType.ENTITY_MEMORY}
# Smart events are changed through EventService (time, status, reminders,
# outcome), not through the entity edit path, but the agent may update them.
UPDATABLE_TYPES = EDITABLE_TYPES | {UserDataType.SMART_EVENT}

# Layer and evidence status a new item starts with (Orchestration §2 / §3).
# Facts and plans the user stated are confirmed by the statement itself;
# everything inferred starts as a hypothesis.
TYPE_DEFAULTS = {
    UserDataType.ENTITY_MEMORY: (UserModelLayer.SELF_REPORTED, EvidenceStatus.CONFIRMED),
    UserDataType.SMART_EVENT: (UserModelLayer.SELF_REPORTED, EvidenceStatus.CONFIRMED),
    UserDataType.KPI_RESULT: (UserModelLayer.OBJECTIVE, EvidenceStatus.SUPPORTED),
    UserDataType.GOAL_CHALLENGE: (UserModelLayer.CONTEXTUAL, EvidenceStatus.HYPOTHESIS),
    UserDataType.GOAL_STATE: (UserModelLayer.SELF_REPORTED, EvidenceStatus.SUPPORTED),
    UserDataType.OBSERVATION: (UserModelLayer.CONTEXTUAL, EvidenceStatus.SUPPORTED),
    UserDataType.HYPOTHESIS: (UserModelLayer.CONTEXTUAL, EvidenceStatus.HYPOTHESIS),
    UserDataType.OPEN_LOOP: (UserModelLayer.SELF_REPORTED, EvidenceStatus.CONFIRMED),
}
# Restating one of these is the user confirming it again.
USER_STATED_TYPES = {UserDataType.ENTITY_MEMORY, UserDataType.SMART_EVENT}

# What the user's reaction to an item means for its status. KPIs are
# objective data: feedback on them is kept for review, the status stays.
FEEDBACK_STATUS = {
    UserDataFeedbackType.AGREE: EvidenceStatus.CONFIRMED,
    UserDataFeedbackType.PARTIALLY_AGREE: EvidenceStatus.SUPPORTED,
    UserDataFeedbackType.UNSURE: EvidenceStatus.HYPOTHESIS,
    UserDataFeedbackType.DISAGREE: EvidenceStatus.REJECTED,
    UserDataFeedbackType.CORRECTION: EvidenceStatus.REJECTED,
    UserDataFeedbackType.REMOVE: EvidenceStatus.REJECTED,
}
NO_STATUS_FEEDBACK_TYPES = {UserDataType.KPI_RESULT}

MAX_EDIT_VALUE_LENGTH = 1000

_change_context = contextvars.ContextVar("user_data_change", default=None)


@contextmanager
def user_data_change(*, changed_by, source=None, reason="", session=None):
    """Attribute the UserData versions created inside this block."""
    token = _change_context.set(
        {"source": source, "changed_by": changed_by, "reason": reason, "session": session}
    )
    try:
        yield
    finally:
        _change_context.reset(token)


def _resolve_session(user_id, session):
    if session is None or isinstance(session, UserSession):
        return session
    return UserSession.objects.filter(session_key=session, user_id=user_id).first()


def _add_version(row, change_type, changed_by, reason=""):
    UserDataVersion.objects.create(
        user_data=row,
        version=row.version,
        value=row.value,
        change_type=change_type,
        changed_by=changed_by,
        source=row.source,
        source_ref=row.source_ref,
        evidence_status=row.evidence_status,
        reason=reason,
        session=row.session,
    )


def merge_evidence_status(current, proposed):
    """Status a system write may move an item to. Only the user's own
    confirmation reopens a rejected item, and a system re-inference never
    downgrades what the user confirmed (Orchestration §3)."""
    if not proposed or proposed == current:
        return current
    if current == EvidenceStatus.REJECTED and proposed != EvidenceStatus.CONFIRMED:
        return current
    if current == EvidenceStatus.CONFIRMED and proposed != EvidenceStatus.REJECTED:
        return current
    return proposed


def record_value(user_id, data_type, key, value, *, source, source_ref="", session=None,
                 evidence_status=None, layer=None, confidence=None, half_life_days=None):
    """Create or update one item. Returns (row, changed). An unchanged value
    writes nothing; a changed one bumps the version and appends to history.
    evidence_status / layer default to TYPE_DEFAULTS for a new item."""
    context = _change_context.get() or {}
    source = context.get("source") or source
    changed_by = context.get("changed_by", UserDataActor.SYSTEM)
    reason = context.get("reason", "")
    session = context.get("session") or session
    default_layer, default_status = TYPE_DEFAULTS.get(data_type, ("", EvidenceStatus.UNKNOWN))

    with transaction.atomic():
        row = (
            UserData.objects.select_for_update()
            .filter(user_id=user_id, data_type=data_type, key=key)
            .first()
        )
        if row is None:
            try:
                with transaction.atomic():
                    row = UserData.objects.create(
                        user_id=user_id,
                        data_type=data_type,
                        key=key,
                        value=value,
                        source=source,
                        source_ref=source_ref,
                        session=session,
                        last_changed_by=changed_by,
                        layer=layer or default_layer,
                        evidence_status=evidence_status or default_status,
                        confidence=confidence,
                        half_life_days=half_life_days,
                        status_changed_at=timezone.now(),
                    )
            except IntegrityError:
                # Another writer created it first; fall through to update it.
                row = UserData.objects.select_for_update().get(
                    user_id=user_id, data_type=data_type, key=key
                )
            else:
                _add_version(row, UserDataChangeType.CREATED, changed_by, reason)
                return row, True

        # A smart event also changes by itself (expiring, processing): only
        # the user's own change counts as restating it.
        system_event_change = data_type == UserDataType.SMART_EVENT and changed_by != UserDataActor.USER
        if data_type in USER_STATED_TYPES and row.value != value and not system_event_change:
            evidence_status = evidence_status or default_status
        new_status = merge_evidence_status(row.evidence_status, evidence_status)
        status_changed = new_status != row.evidence_status

        if row.is_active and row.value == value and not status_changed:
            if confidence is not None and confidence != row.confidence:
                row.confidence = confidence
                row.save(update_fields=["confidence", "updated_at"])
            # Decay and layer are metadata: no new version, and updated_at is
            # left alone so a fact's age still means "last time it changed".
            meta = {}
            if half_life_days is not None and half_life_days != row.half_life_days:
                meta["half_life_days"] = half_life_days
            if layer and layer != row.layer:
                meta["layer"] = layer
            if meta:
                UserData.objects.filter(pk=row.pk).update(**meta)
            return row, False

        change_type = UserDataChangeType.UPDATED if row.is_active else UserDataChangeType.RESTORED
        row.value = value
        row.source = source
        row.source_ref = source_ref
        row.session = session or row.session
        row.last_changed_by = changed_by
        row.is_active = True
        if layer:
            row.layer = layer
        if confidence is not None:
            row.confidence = confidence
        if half_life_days is not None:
            row.half_life_days = half_life_days
        if status_changed:
            row.evidence_status = new_status
            row.status_changed_at = timezone.now()
        row.version += 1
        row.save()
        _add_version(row, change_type, changed_by, reason)
        return row, True


def set_evidence_status(row, status, *, changed_by=UserDataActor.SYSTEM, reason="", aspect=""):
    """Move an item (or one aspect of a list item) to a status, as the user
    or the synthesis decided. Unlike record_value this is not merged: a user
    disagreeing rejects even a confirmed item."""
    if aspect:
        aspect_status = dict(row.aspect_status or {})
        if aspect_status.get(aspect) == status:
            return False
        aspect_status[aspect] = status
        row.aspect_status = aspect_status
        row.save(update_fields=["aspect_status", "updated_at"])
        return True

    if row.evidence_status == status:
        return False
    row.evidence_status = status
    row.status_changed_at = timezone.now()
    row.last_changed_by = changed_by
    row.version += 1
    row.save()
    _add_version(row, UserDataChangeType.UPDATED, changed_by, reason or f"status → {status}")
    return True


def archive_missing(user_id, data_type, present_keys, *, source):
    """Archive active items of this type that are no longer in the source.
    The value is kept; the archive is itself a version."""
    context = _change_context.get() or {}
    changed_by = context.get("changed_by", UserDataActor.SYSTEM)
    reason = context.get("reason", "")

    archived = 0
    with transaction.atomic():
        rows = (
            UserData.objects.select_for_update()
            .filter(user_id=user_id, data_type=data_type, is_active=True)
            .exclude(key__in=list(present_keys))
        )
        for row in rows:
            row.is_active = False
            row.version += 1
            row.source = context.get("source") or source
            row.last_changed_by = changed_by
            row.save()
            _add_version(row, UserDataChangeType.ARCHIVED, changed_by, reason)
            archived += 1
    return archived


# --------------------------------------------------------------------------
# Sync from source tables
# --------------------------------------------------------------------------

def flatten_entities(entities, prefix=""):
    flattened = {}
    for key, value in (entities or {}).items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            flattened.update(flatten_entities(value, path))
        elif value not in (None, "", []):
            flattened[path] = value
    return flattened


def sync_entity_memory(user_id, entities=None, updated_at=None):
    from aiflow.core.database.entitys import clean_entities

    if entities is None:
        memory = UserEntityMemory.objects.filter(user_id=user_id).first()
        entities = memory.entities if memory else {}
        updated_at = memory.updated_at if memory else None

    facts = flatten_entities(clean_entities(entities))
    for path, value in facts.items():
        # Self-reported, with the decay its tier gives it (fixed: none).
        record_value(
            user_id, UserDataType.ENTITY_MEMORY, path, value,
            source=UserDataSource.MEMORY_EXTRACTOR, source_ref="UserEntityMemory",
            layer=UserModelLayer.SELF_REPORTED,
            half_life_days=entity_schema.half_life_days(path),
        )
    archive_missing(user_id, UserDataType.ENTITY_MEMORY, facts.keys(), source=UserDataSource.MEMORY_EXTRACTOR)
    if updated_at is not None:
        # When the memory itself was last saved, for the entity-memory API
        # (kept on every fact row, archived ones too). Not versioned.
        UserData.objects.filter(user_id=user_id, data_type=UserDataType.ENTITY_MEMORY).update(
            source_meta={"memory_updated_at": updated_at.isoformat()},
        )


def _kpi_value(kpi):
    return {field: getattr(kpi, field) or {} for field in KPI_FIELDS}


def sync_kpi_result(kpi):
    record_value(
        kpi.user_id, UserDataType.KPI_RESULT, kpi.calculation_date.isoformat(), _kpi_value(kpi),
        source=UserDataSource.KPI_BACKEND, source_ref=f"KpiResult:{kpi.pk}",
    )


def flatten_goal_challenges(goal_challenges):
    """One item per category, e.g. goals.explicitGoals, so feedback can point
    at a category while small rewording inside it stays a new version."""
    items = {}
    for section, content in (goal_challenges or {}).items():
        if isinstance(content, dict):
            for category, value in content.items():
                if value not in (None, "", [], {}):
                    items[f"{section}.{category}"] = value
        elif content not in (None, "", [], {}):
            items[str(section)] = content
    return items


def sync_goal_challenges(user_id, goal_challenges=None):
    if goal_challenges is None:
        profile = UserProfile.objects.filter(user_id=user_id).only("goal_challenges").first()
        goal_challenges = profile.goal_challenges if profile else {}

    items = flatten_goal_challenges(goal_challenges)
    for key, value in items.items():
        record_value(
            user_id, UserDataType.GOAL_CHALLENGE, key, value,
            source=UserDataSource.GOALS_AGENT, source_ref="UserProfile.goal_challenges",
        )
    archive_missing(user_id, UserDataType.GOAL_CHALLENGE, items.keys(), source=UserDataSource.GOALS_AGENT)


def _smart_event_value(event):
    # Delivery bookkeeping (locks, retries, notified flags in metadata) is left
    # out so it does not create a new version on every cron tick.
    return {
        "event_type": event.event_type,
        "status": event.status,
        "execute_at": event.execute_at.isoformat() if event.execute_at else None,
        "payload": event.payload or {},
        "outcome": event.outcome,
        "recurrence_key": event.recurrence_key,
        "user_response": (event.metadata or {}).get("user_response"),
    }


def _iso(value):
    return value.isoformat() if value else None


def _smart_event_meta(event):
    """What the smart events API returns besides the versioned value. It
    changes on every delivery tick, so it is stored without a version."""
    return {
        # The event's own session; UserData.session is the session of the last change.
        "session_id": event.session.session_key if event.session_id else None,
        "priority": event.priority,
        "metadata": event.metadata or {},
        "retry_count": event.retry_count,
        "last_error": event.last_error,
        "created_at": _iso(event.created_at),
        "updated_at": _iso(event.updated_at),
    }


def sync_smart_event(event):
    row, _ = record_value(
        event.user_id, UserDataType.SMART_EVENT, str(event.pk), _smart_event_value(event),
        source=UserDataSource.SMART_EVENT, source_ref=f"SmartEvent:{event.pk}",
        session=event.session if event.session_id else None,
    )
    meta = _smart_event_meta(event)
    if row.source_meta != meta:
        # update(): no version, and updated_at keeps meaning "the value changed".
        UserData.objects.filter(pk=row.pk).update(source_meta=meta)
        row.source_meta = meta


def archive_item(user_id, data_type, key, *, source):
    context = _change_context.get() or {}
    changed_by = context.get("changed_by", UserDataActor.SYSTEM)
    with transaction.atomic():
        row = (
            UserData.objects.select_for_update()
            .filter(user_id=user_id, data_type=data_type, key=key, is_active=True)
            .first()
        )
        if row is None:
            return False
        row.is_active = False
        row.version += 1
        row.source = context.get("source") or source
        row.last_changed_by = changed_by
        row.save()
        _add_version(row, UserDataChangeType.ARCHIVED, changed_by, context.get("reason", ""))
    return True


def sync_user(user_id):
    """Reconcile every source for one user. Catches changes made with
    queryset.update(), which skips the post_save signals."""
    sync_entity_memory(user_id)
    sync_goal_challenges(user_id)

    kpis = list(KpiResult.objects.filter(user_id=user_id))
    for kpi in kpis:
        sync_kpi_result(kpi)
    archive_missing(
        user_id, UserDataType.KPI_RESULT,
        [kpi.calculation_date.isoformat() for kpi in kpis], source=UserDataSource.KPI_BACKEND,
    )

    events = list(SmartEvent.objects.filter(user_id=user_id).select_related("session"))
    for event in events:
        sync_smart_event(event)
    archive_missing(
        user_id, UserDataType.SMART_EVENT, [str(event.pk) for event in events],
        source=UserDataSource.SMART_EVENT,
    )


# --------------------------------------------------------------------------
# Read (API views): the shapes the source tables used to give
# --------------------------------------------------------------------------

def unflatten_entities(facts):
    """{"professional.job": "nurse"} -> {"professional": {"job": "nurse"}}."""
    nested = {}
    for path in sorted(facts):
        parts = path.split(".")
        node = nested
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = node[part] = {}
            node = child
        node[parts[-1]] = facts[path]
    return nested


def entity_memory_view(user_id):
    """(entities, updated_at) as the entity-memory API returned them from
    UserEntityMemory: every active fact (rejected ones too, as before),
    nested, cleaned. updated_at is when the memory was last saved (kept by
    sync_entity_memory), else the last change to any fact; None with no facts
    yet."""
    from django.db.models import Max

    from aiflow.core.database.entitys import clean_entities

    rows = UserData.objects.filter(user_id=user_id, data_type=UserDataType.ENTITY_MEMORY)
    facts = dict(rows.filter(is_active=True).values_list("key", "value"))
    saved = [_parse_iso((meta or {}).get("memory_updated_at")) for meta in rows.values_list("source_meta", flat=True)]
    saved = [value for value in saved if value]
    updated_at = max(saved) if saved else rows.aggregate(last=Max("updated_at"))["last"]
    return clean_entities(unflatten_entities(facts)), updated_at


def smart_event_rows(user_id, *, session_id=None, status=None, event_type=None, date_from=None, date_to=None):
    """The user's smart events from UserData, newest first by the event's own
    created_at, with the smart events API's filters."""
    from datetime import timedelta

    from django.db.models import F
    from django.db.models.fields.json import KeyTextTransform

    rows = (
        UserData.objects.filter(user_id=user_id, data_type=UserDataType.SMART_EVENT, is_active=True)
        .select_related("session")
        .annotate(event_created_at=KeyTextTransform("created_at", "source_meta"))
    )
    if session_id:
        rows = rows.filter(source_meta__session_id=session_id)
    if status:
        rows = rows.filter(value__status=status)
    if event_type:
        rows = rows.filter(value__event_type=event_type)
    # ISO strings in UTC sort like the datetimes they hold.
    if date_from:
        rows = rows.filter(event_created_at__gte=date_from.isoformat())
    if date_to:
        rows = rows.filter(event_created_at__lt=(date_to + timedelta(days=1)).isoformat())
    return rows.order_by(F("event_created_at").desc(nulls_last=True), "-created_at")


def _parse_iso(value):
    from django.utils.dateparse import parse_datetime

    return parse_datetime(value) if isinstance(value, str) and value else None


def smart_event_view(row):
    """One smart event in the shape of SmartEventSerializer."""
    value = row.value if isinstance(row.value, dict) else {}
    meta = row.source_meta if isinstance(row.source_meta, dict) else {}
    return {
        "id": row.key,
        "event_type": value.get("event_type"),
        "status": value.get("status"),
        "session_id": (
            meta["session_id"] if "session_id" in meta
            else (row.session.session_key if row.session_id else None)
        ),
        "execute_at": _parse_iso(value.get("execute_at")),
        "priority": meta.get("priority"),
        "payload": value.get("payload") or {},
        "metadata": meta.get("metadata") or {},
        "retry_count": meta.get("retry_count"),
        "last_error": meta.get("last_error"),
        # Before the first sync with source_meta: the row's own times.
        "created_at": _parse_iso(meta.get("created_at")) or row.created_at,
        "updated_at": _parse_iso(meta.get("updated_at")) or row.updated_at,
    }


# --------------------------------------------------------------------------
# Read (agent view)
# --------------------------------------------------------------------------

def _agent_value(row):
    """What the agent may see. KPI raw scores and methodology stay internal
    (NPS disclosure rules), so only status and range are exposed."""
    value = row.value
    if row.data_type == UserDataType.KPI_RESULT and isinstance(value, dict):
        return {
            field: {
                "status": (blob or {}).get("status"),
                "inDesiredRange": (blob or {}).get("inDesiredRange"),
            }
            for field, blob in value.items()
            if blob
        }
    if row.data_type == UserDataType.GOAL_CHALLENGE and isinstance(value, list):
        return [
            {
                "title": item.get("title"),
                "trend": item.get("trend"),
                "summary": item.get("summary"),
            }
            if isinstance(item, dict) else item
            for item in value
        ]
    return value


def _truncate(value, limit=600):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "…"


def list_user_data_for_agent(user_id, data_type=None, limit=60):
    sync_user(user_id)
    rows = UserData.objects.filter(user_id=user_id, is_active=True)
    if data_type:
        rows = rows.filter(data_type=data_type)
    if data_type in (None, UserDataType.KPI_RESULT):
        # Older KPI snapshots add little; keep the two newest like the prompt.
        old_kpis = list(
            UserData.objects.filter(user_id=user_id, is_active=True, data_type=UserDataType.KPI_RESULT)
            .order_by("-key")
            .values_list("pk", flat=True)[2:]
        )
        rows = rows.exclude(pk__in=old_kpis)
    rows = rows.order_by("data_type", "-updated_at")[:limit]
    return [
        {
            "item_id": row.pk,
            "type": row.data_type,
            "key": row.key,
            "value": _truncate(_agent_value(row)),
            "source": row.source,
            "status": row.evidence_status,
            "editable": row.data_type in UPDATABLE_TYPES,
            "updated_at": row.updated_at.date().isoformat(),
        }
        for row in rows
    ]


# --------------------------------------------------------------------------
# User edit and feedback
# --------------------------------------------------------------------------

def _entity_patch(entities, parts, value):
    """Build a save_user_entities patch that sets (or with None clears) one
    dotted path. The merge works two levels deep, so deeper paths send the
    whole second-level subtree."""
    if len(parts) <= 2:
        patch = value
        for part in reversed(parts):
            patch = {part: patch}
        return patch

    subtree = json.loads(json.dumps((entities.get(parts[0]) or {}).get(parts[1]) or {}))
    node = subtree
    for part in parts[2:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    if value is None:
        node.pop(parts[-1], None)
    else:
        node[parts[-1]] = value
    return {parts[0]: {parts[1]: subtree or None}}


def _parse_edit_value(raw):
    raw = raw.strip()
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    return parsed if isinstance(parsed, (list, dict)) else raw


def apply_user_edit(user_id, item_id, new_value, *, remove=False, reason="", session=None,
                    changed_by=UserDataActor.USER, channel=UserDataFeedbackChannel.AGENT_TOOL):
    """Edit or remove an editable item on the user's behalf. The change goes
    to the source table, the new version is attributed to the user, and the
    edit is logged as applied feedback."""
    from aiflow.core.database.entitys import clean_entities, save_user_entities

    row = UserData.objects.filter(pk=item_id, user_id=user_id).first()
    if row is None:
        return {"success": False, "reason": "item_not_found"}
    if row.data_type not in EDITABLE_TYPES:
        return {"success": False, "reason": "not_editable_use_feedback"}
    if not row.is_active:
        return {"success": False, "reason": "item_archived"}

    value = None
    if not remove:
        if not isinstance(new_value, str) or not new_value.strip() or len(new_value) > MAX_EDIT_VALUE_LENGTH:
            return {"success": False, "reason": "invalid_value"}
        value = _parse_edit_value(new_value)

    session_obj = _resolve_session(user_id, session)
    previous_version, previous_value = row.version, row.value

    with transaction.atomic():
        memory = UserEntityMemory.objects.select_for_update().filter(user_id=user_id).first()
        current = clean_entities(memory.entities if memory else {})
        patch = _entity_patch(current, row.key.split("."), value)
        with user_data_change(
            source=UserDataSource.USER_EDIT, changed_by=changed_by, reason=reason, session=session_obj,
        ):
            save_user_entities.func(user_id, current, patch)
            # The post_save signal already syncs; this direct call keeps the
            # edit recorded even if the signal's sync failed and was logged.
            sync_entity_memory(user_id)

        row.refresh_from_db()
        if row.version == previous_version:
            return {"success": True, "changed": False, "reason": "value_unchanged_or_rejected"}

        feedback = UserDataFeedback.objects.create(
            user_id=user_id,
            user_data=row,
            data_version=previous_version,
            value_snapshot=previous_value,
            feedback_type=UserDataFeedbackType.REMOVE if remove else UserDataFeedbackType.CORRECTION,
            comment=reason,
            suggested_value=value,
            channel=channel,
            session=session_obj,
            status=UserDataFeedbackStatus.APPLIED,
            resulting_version=row.version,
        )

    return {
        "success": True,
        "changed": True,
        "item_id": row.pk,
        "key": row.key,
        "removed": not row.is_active,
        "version": row.version,
        "feedback_id": feedback.pk,
    }


# --------------------------------------------------------------------------
# Add (agent tool)
# --------------------------------------------------------------------------

# Item types the agent may add during a conversation. Each is written to its
# source table; the post_save signal mirrors it into UserData.
ADDABLE_TYPES = {UserDataType.ENTITY_MEMORY, UserDataType.SMART_EVENT}
SMART_EVENT_TYPES = {"EVENT", "TASK", "REMINDER"}
MAX_EVENT_PAYLOAD_LENGTH = 240

# Entity-memory paths ("category.field") the agent may write, from the one
# schema the extraction prompts also use (aiflow/workflow/entity_schema.py).
# identity.preferred_name is accepted but is never stored (clean_entities
# drops name fields).
ENTITY_FIELDS = entity_schema.ENTITY_FIELDS


def _active_item(user_id, data_type, key):
    return (
        UserData.objects.filter(user_id=user_id, data_type=data_type, key=key, is_active=True)
        .only("pk", "key", "version", "evidence_status")
        .first()
    )


def add_entity_fact_if_new(user_id, key, value, session=None):
    """Session-end safety net for a fact KAION did not save during the
    conversation. Only fills a field that has never held a value, so it cannot
    overwrite a fact or bring back one the user rejected or removed. Speaking
    preferences and goals have their own paths. Returns True when saved."""
    parts = str(key or "").strip().split(".")
    if len(parts) != 2 or parts[0] in ("speaking", "goals") or parts[1] not in ENTITY_FIELDS.get(parts[0], ()):
        return False
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_EDIT_VALUE_LENGTH:
        return False
    key = ".".join(parts)
    if UserData.objects.filter(user_id=user_id, data_type=UserDataType.ENTITY_MEMORY, key=key).exists():
        return False
    result = _add_entity_fact(
        user_id, key, value.strip(), _resolve_session(user_id, session),
        source=UserDataSource.SESSION_SYNTHESIS, changed_by=UserDataActor.SYSTEM,
    )
    return result["success"]


def _add_entity_fact(user_id, key, value, session_obj,
                     source=UserDataSource.MEMORY_EXTRACTOR, changed_by=UserDataActor.USER):
    from aiflow.core.database.entitys import clean_entities, save_user_entities

    parts = key.split(".")
    with transaction.atomic():
        memory = UserEntityMemory.objects.select_for_update().filter(user_id=user_id).first()
        current = clean_entities(memory.entities if memory else {})
        with user_data_change(source=source, changed_by=changed_by, session=session_obj):
            merged = save_user_entities.func(user_id, current, _entity_patch(current, parts, value))
            # The post_save signal already syncs; this keeps the add recorded
            # even if the signal's sync failed and was only logged.
            sync_entity_memory(user_id)

    row = _active_item(user_id, UserDataType.ENTITY_MEMORY, key)
    if row is None:
        # Sanitizing dropped it (an invalid speaking value, or a name field).
        return {"success": False, "reason": "value_rejected"}
    return {
        "success": True,
        "changed": merged != current,
        "item_id": row.pk,
        "type": UserDataType.ENTITY_MEMORY,
        "key": row.key,
        "version": row.version,
    }


def _session_timezone(session_obj):
    """The client's IANA zone for this session, or None."""
    context = getattr(session_obj, "client_time_context", None) or {}
    tz_name = context.get("timezone") if isinstance(context, dict) else None
    return tz_name if isinstance(tz_name, str) and tz_name.strip() else None


def _add_smart_event(user_id, session, event_type, payload, execute_at, recurrence_key, *,
                     time_given=True, changed_by=UserDataActor.USER, origin=None):
    from aiflow.core.managers.smart_event import EVENT_ORIGIN_REALTIME, EventService

    event_type = (event_type or "EVENT").strip().upper()
    if event_type not in SMART_EVENT_TYPES:
        return {"success": False, "reason": "invalid_event_type"}

    session_obj = _resolve_session(user_id, session)
    tz_name = _session_timezone(session_obj)
    with user_data_change(
        source=UserDataSource.SMART_EVENT, changed_by=changed_by, session=session_obj,
    ):
        event = EventService.emit(
            user=user_id,
            session=session_obj,
            event_type=event_type,
            payload={"raw": payload[:MAX_EVENT_PAYLOAD_LENGTH]},
            execute_at=execute_at or None,
            recurrence_key=recurrence_key or None,
            tz_name=tz_name,
            time_given=time_given,
            origin=origin or EVENT_ORIGIN_REALTIME,
        )
        if event is None:
            return {"success": False, "skipped": True, "reason": "no_valid_future_time"}
        # Same as the entity path: do not depend on the signal alone.
        sync_smart_event(event)
    row = _active_item(user_id, UserDataType.SMART_EVENT, str(event.pk))
    local_execute_at = event.execute_at.astimezone(EventService._get_user_timezone(event.user, tz_name))
    deduplicated = getattr(event, "deduplicated", False)
    result = {
        "success": True,
        "changed": not deduplicated,
        "item_id": row.pk if row else None,
        "type": UserDataType.SMART_EVENT,
        "key": str(event.pk),
        "event_type": event.event_type,
        "execute_at": event.execute_at.isoformat(),
        "local_execute_at": local_execute_at.isoformat(),
        "time_defaulted": bool((event.metadata or {}).get("time_defaulted")),
        "status": event.status,
    }
    if deduplicated:
        # Already tracked: tell the agent so it updates instead of re-adding.
        result["duplicate"] = True
    return result


def add_extracted_smart_event(user_id, session, *, value, execute_at, time_given=True,
                              event_type="EVENT", recurrence_key=""):
    """Add a plan found by the session-close review (not by the live agent).

    Attributed to the system, and de-duplicated against what the live agent
    already saved, like any add.
    """
    from aiflow.core.managers.smart_event import EVENT_ORIGIN_SESSION_CLOSE

    if not isinstance(value, str) or not value.strip() or len(value) > MAX_EDIT_VALUE_LENGTH:
        return {"success": False, "reason": "invalid_value"}
    return _add_smart_event(
        user_id, session, event_type, value.strip(), execute_at, recurrence_key,
        time_given=time_given, changed_by=UserDataActor.SYSTEM, origin=EVENT_ORIGIN_SESSION_CLOSE,
    )


def add_user_data_item(user_id, data_type, *, key="", value="", session=None,
                       event_type="EVENT", execute_at="", recurrence_key="", time_given=True):
    """Add one item the user stated to their user model.

    entity_memory: key is a "category.field" path and value the fact (a JSON
    list or object is stored as such). Adding to an existing key replaces it,
    and the previous value is kept as a version.
    smart_event: value is the short plan text and execute_at its future time
    (ISO 8601). A bare date (YYYY-MM-DD) or time_given=False sets it to 09:00
    local time on that day. A missing or past time writes nothing; the same
    plan on the same day returns the existing one with duplicate=True.
    """
    if data_type not in ADDABLE_TYPES:
        return {"success": False, "reason": "unsupported_data_type"}
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_EDIT_VALUE_LENGTH:
        return {"success": False, "reason": "invalid_value"}
    value = value.strip()

    if data_type == UserDataType.SMART_EVENT:
        return _add_smart_event(
            user_id, session, event_type, value, execute_at, recurrence_key, time_given=time_given,
        )

    requested_key = (key or "").strip()
    key = entity_schema.resolve_key(requested_key)
    if key is None:
        # Give the model the valid keys so it can retry with one of them.
        return {"success": False, "reason": "unsupported_key",
                "valid_keys": entity_schema.key_list()}
    if key != requested_key:
        logger.info("add_user_data key %s mapped to %s", requested_key, key)

    parsed = _parse_edit_value(value)
    if key == "speaking.avoid_topics" and isinstance(parsed, str):
        parsed = [topic.strip() for topic in parsed.split(",") if topic.strip()]
    return _add_entity_fact(user_id, key, parsed, _resolve_session(user_id, session))


# --------------------------------------------------------------------------
# Update (agent tool)
# --------------------------------------------------------------------------

SMART_EVENT_STATUSES = {"pending", "completed", "cancelled"}
REMINDER_SETTINGS = {"on", "off"}


def resolve_item(user_id, item_ref):
    """The UserData row an agent reference points at: its item_id, or a smart
    event id (the "id" in USER UPCOMING EVENTS, which is the item's key)."""
    ref = str(item_ref or "").strip()
    if not ref:
        return None
    rows = UserData.objects.filter(user_id=user_id)
    if ref.isdigit():
        return rows.filter(pk=int(ref)).first()
    return rows.filter(data_type=UserDataType.SMART_EVENT, key=ref).first()


def update_smart_event_item(user_id, row, *, new_value="", remove=False, status="", execute_at="",
                            remind_at="", reminders="", outcome="", reason="", session=None):
    """Change an existing smart event in place: never creates a new one.

    execute_at moves the plan itself; remind_at only sets when to bring it up.
    remove=True is the same as status="cancelled".
    """
    from aiflow.core.managers.smart_event import EventService

    status = "cancelled" if remove else (status or "").strip().lower()
    reminders = (reminders or "").strip().lower()
    new_value = (new_value or "").strip()
    outcome = (outcome or "").strip()
    execute_at = (execute_at or "").strip()
    remind_at = (remind_at or "").strip()

    if status and status not in SMART_EVENT_STATUSES:
        return {"success": False, "reason": "invalid_status"}
    if reminders and reminders not in REMINDER_SETTINGS:
        return {"success": False, "reason": "invalid_reminders"}
    if len(new_value) > MAX_EVENT_PAYLOAD_LENGTH:
        return {"success": False, "reason": "invalid_value"}
    if not any((status, reminders, new_value, outcome, execute_at, remind_at)):
        return {"success": False, "reason": "nothing_to_update"}

    event = SmartEvent.objects.filter(pk=row.key, user_id=user_id).first()
    if event is None:
        return {"success": False, "reason": "item_not_found"}
    previous_execute_at = event.execute_at
    previous_remind_at = (event.metadata or {}).get("remind_at")

    session_obj = _resolve_session(user_id, session)
    with transaction.atomic(), user_data_change(
        source=UserDataSource.SMART_EVENT, changed_by=UserDataActor.USER, reason=reason, session=session_obj,
    ):
        event = EventService.update_status(
            event.pk,
            status or None,
            reason or None,
            execute_at or None,
            new_value or None,
            outcome=outcome or None,
            remind_at=remind_at or None,
            reminders=reminders or None,
            user=user_id,
        )
        if event is None:
            return {"success": False, "reason": "item_not_found"}
        sync_smart_event(event)

    result = {
        "success": True,
        "item_id": row.pk,
        "event_id": str(event.pk),
        "status": event.status,
        "execute_at": event.execute_at.isoformat() if event.execute_at else None,
        "time_defaulted": bool((event.metadata or {}).get("time_defaulted")),
    }
    # EventService silently ignores a time that is missing, unparseable or
    # already past. Say so, so the agent does not believe the plan moved.
    if execute_at and event.execute_at == previous_execute_at:
        result["execute_at_ignored"] = "no_valid_future_time"
    if remind_at and (event.metadata or {}).get("remind_at") == previous_remind_at:
        result["remind_at_ignored"] = "no_valid_future_time"
    if status == "pending" and event.status != "pending":
        result["status_ignored"] = "an expired plan reopens only with a new future execute_at"
    return result


def update_user_data_item(user_id, item_ref, *, new_value="", remove=False, reason="", session=None,
                          status="", execute_at="", remind_at="", reminders="", outcome=""):
    """Agent update of one existing item: an entity fact or a smart event."""
    row = resolve_item(user_id, item_ref)
    if row is None:
        return {"success": False, "reason": "item_not_found"}
    if not row.is_active:
        return {"success": False, "reason": "item_archived"}
    if row.data_type == UserDataType.SMART_EVENT:
        return update_smart_event_item(
            user_id, row, new_value=new_value, remove=remove, status=status, execute_at=execute_at,
            remind_at=remind_at, reminders=reminders, outcome=outcome, reason=reason, session=session,
        )
    return apply_user_edit(user_id, row.pk, new_value, remove=remove, reason=reason, session=session)


def record_feedback(user_id, item_id, feedback_type, *, comment="", aspect="", suggested_value=None,
                    session=None, channel=UserDataFeedbackChannel.AGENT_TOOL):
    row = UserData.objects.filter(pk=item_id, user_id=user_id).first()
    if row is None:
        return {"success": False, "reason": "item_not_found"}
    if feedback_type not in UserDataFeedbackType.values:
        return {"success": False, "reason": "invalid_feedback_type"}

    with transaction.atomic():
        feedback = UserDataFeedback.objects.create(
            user_id=user_id,
            user_data=row,
            data_version=row.version,
            value_snapshot=row.value,
            feedback_type=feedback_type,
            aspect=aspect[:255],
            comment=comment,
            suggested_value=suggested_value,
            channel=channel,
            session=_resolve_session(user_id, session),
        )
        # The user validating or rejecting an item is what moves it between
        # the validated, provisional and rejected layers (Orchestration §15).
        status = FEEDBACK_STATUS.get(feedback_type)
        status_changed = False
        if status and row.data_type not in NO_STATUS_FEEDBACK_TYPES:
            status_changed = set_evidence_status(
                row, status, changed_by=UserDataActor.USER, reason=comment, aspect=aspect[:255],
            )
    return {
        "success": True,
        "feedback_id": feedback.pk,
        "item_id": row.pk,
        "version": row.version,
        "status": (row.aspect_status or {}).get(aspect) if aspect else row.evidence_status,
        "status_changed": status_changed,
    }


def review_feedback(feedback, status, reviewer, note=""):
    feedback.status = status
    feedback.reviewed_by = reviewer
    feedback.reviewed_at = timezone.now()
    if note:
        feedback.review_note = note
    feedback.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note"])
