"""Longitudinal user model on top of UserData (Conversation Orchestration
§2, §3, §13, §15).

UserData already keeps every item with its source and history. This module
adds the user-model view of it: items grouped by evidence status
(validated / provisional / rejected / open loops), and the writer for the
session-end synthesis.

Value shapes of the types the synthesis writes:
    goal_state   {goal, point_a, point_b, user_barrier, kaion_hypothesis, progress: [{date, note}]}
    observation  {statement, domain, evidence: [..]}
    hypothesis   {statement, domain, evidence: [..], basis}
    open_loop    {description, kind, due_date, salience, goal_key, outcome?}
"""

import copy
import logging
import re
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from aiflow.core.database.user_data import (
    _add_version,
    add_entity_fact_if_new,
    record_value,
    set_evidence_status,
    user_data_change,
)
from aiflow.models import (
    EvidenceStatus,
    UserData,
    UserDataActor,
    UserDataChangeType,
    UserDataSource,
    UserDataType,
    UserModelLayer,
    UserProfile,
)
from aiflow.workflow import entity_schema

logger = logging.getLogger(__name__)

MODEL_TYPES = (
    UserDataType.GOAL_STATE,
    UserDataType.OBSERVATION,
    UserDataType.HYPOTHESIS,
    UserDataType.OPEN_LOOP,
    UserDataType.GOAL_CHALLENGE,
)
# Items the synthesis may validate or reject by id.
VALIDATABLE_TYPES = {
    UserDataType.GOAL_STATE,
    UserDataType.OBSERVATION,
    UserDataType.HYPOTHESIS,
    UserDataType.OPEN_LOOP,
    UserDataType.GOAL_CHALLENGE,
    UserDataType.ENTITY_MEMORY,
}
OPEN_LOOP_KINDS = {"event", "commitment", "experiment", "unresolved"}
# Where a hypothesis came from decides its layer (§2).
BASIS_LAYERS = {
    "conversation": UserModelLayer.CONTEXTUAL,
    "profiling": UserModelLayer.PROFILING,
    "objective": UserModelLayer.OBJECTIVE,
}
OPEN_LOOP_HALF_LIFE = {"event": 3, "commitment": 7, "experiment": 10, "unresolved": 14}
GOAL_HALF_LIFE_DAYS = 90
HYPOTHESIS_HALF_LIFE_DAYS = 180

# goal_challenges categories worth showing the realtime model, with the
# number of titles kept per category.
GOAL_CHALLENGE_PROMPT_KEYS = {
    "goals.explicitGoals": 3,
    "goals.implicitGoals": 2,
    "challenges.internalBarriers": 3,
    "challenges.behavioralPatterns": 2,
    "signals.contradictions": 2,
    "signals.avoidancePatterns": 2,
}
MAX_PROGRESS_NOTES = 10
MAX_TEXT = 300


def _slug(value):
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")
    return slug[:80]


def _text(value, limit=MAX_TEXT):
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def _statement(row):
    value = row.value if isinstance(row.value, dict) else {}
    if row.data_type == UserDataType.GOAL_STATE:
        return value.get("goal") or row.key
    if row.data_type == UserDataType.OPEN_LOOP:
        return value.get("description") or row.key
    if isinstance(row.value, dict):
        return value.get("statement") or row.key
    return _text(row.value) or row.key


# --------------------------------------------------------------------------
# Read
# --------------------------------------------------------------------------

def rejected_entity_paths(user_id):
    return list(
        UserData.objects.filter(
            user_id=user_id,
            data_type=UserDataType.ENTITY_MEMORY,
            is_active=True,
            evidence_status=EvidenceStatus.REJECTED,
        ).values_list("key", flat=True)
    )


def stale_entity_paths(user_id, now=None):
    """Dynamic facts (current health, projects, vacation plans…) that have not
    changed for two half-lives: kept in the user model, left out of the
    realtime prompt (entity_schema.is_stale)."""
    now = now or timezone.now()
    rows = UserData.objects.filter(
        user_id=user_id, data_type=UserDataType.ENTITY_MEMORY, is_active=True,
    ).values_list("key", "updated_at")
    return [
        key for key, updated_at in rows
        if updated_at and entity_schema.is_stale(key, (now - updated_at).total_seconds() / 86400)
    ]


def drop_entity_paths(entities, paths):
    """Remove rejected facts from the nested entities dict, so they stop
    influencing personalization (Orchestration §15)."""
    if not paths or not isinstance(entities, dict):
        return entities
    pruned = copy.deepcopy(entities)
    for path in paths:
        parts = path.split(".")
        node = pruned
        for part in parts[:-1]:
            node = node.get(part) if isinstance(node, dict) else None
            if node is None:
                break
        if isinstance(node, dict):
            node.pop(parts[-1], None)
    return pruned


def _goal_challenge_titles(row):
    limit = GOAL_CHALLENGE_PROMPT_KEYS.get(row.key)
    if not limit or not isinstance(row.value, list):
        return []
    aspect_status = row.aspect_status or {}
    items = [
        item for item in row.value
        if isinstance(item, dict)
        and item.get("title")
        and aspect_status.get(item["title"]) != EvidenceStatus.REJECTED
    ]
    items.sort(key=lambda item: item.get("confidence") or 0, reverse=True)
    return [
        {
            "title": item["title"],
            "status": aspect_status.get(item["title"], row.evidence_status),
            "confidence": item.get("confidence"),
        }
        for item in items[:limit]
    ]


def load_user_model(user_id):
    """The user model grouped the way the conversation uses it. Every
    state stays retrievable (§15); only rejected items are kept out of
    personalization by the caller."""
    model = {"validated": [], "provisional": [], "open_loops": [], "rejected": [], "unknown": []}
    goal_rows = []

    rows = UserData.objects.filter(
        user_id=user_id, is_active=True, data_type__in=MODEL_TYPES,
    ).order_by("-updated_at")

    for row in rows:
        if row.data_type == UserDataType.GOAL_CHALLENGE:
            category = row.key.split(".")[-1]
            for item in _goal_challenge_titles(row):
                entry = {
                    "item_id": row.pk,
                    "type": f"goal_challenge.{category}",
                    "text": _text(item["title"]),
                    "status": item["status"],
                    "aspect": item["title"],
                }
                bucket = "validated" if item["status"] == EvidenceStatus.CONFIRMED else "provisional"
                model[bucket].append(entry)
            continue

        value = row.value if isinstance(row.value, dict) else {}
        entry = {
            "item_id": row.pk,
            "type": row.data_type,
            "key": row.key,
            "text": _text(_statement(row)),
            "status": row.evidence_status,
            "confidence": row.confidence,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        if row.data_type == UserDataType.GOAL_STATE:
            entry.update({
                "point_a": _text(value.get("point_a")),
                "point_b": _text(value.get("point_b")),
                "user_barrier": _text(value.get("user_barrier")),
                "kaion_hypothesis": _text(value.get("kaion_hypothesis")),
                "last_progress": _text((value.get("progress") or [{}])[-1].get("note")),
            })
            goal_rows.append(entry)
        if row.data_type == UserDataType.OPEN_LOOP:
            entry.update({
                "kind": value.get("kind") or "unresolved",
                "due_date": value.get("due_date"),
                "salience": value.get("salience"),
                "goal_key": value.get("goal_key") or "",
                "half_life_days": row.half_life_days,
            })

        if row.evidence_status == EvidenceStatus.REJECTED:
            model["rejected"].append(entry)
        elif row.data_type == UserDataType.OPEN_LOOP:
            model["open_loops"].append(entry)
        elif row.evidence_status == EvidenceStatus.CONFIRMED:
            model["validated"].append(entry)
        elif row.evidence_status == EvidenceStatus.UNKNOWN:
            model["unknown"].append(entry)
        else:
            model["provisional"].append(entry)

    # Dimensions that matter and are still missing (§15 UNKNOWN).
    for goal in goal_rows:
        if goal["status"] == EvidenceStatus.REJECTED:
            continue
        for field_name, label in (
            ("point_a", "current state (Point A)"),
            ("point_b", "desired state (Point B)"),
            ("user_barrier", "what the user believes is in the way"),
        ):
            if not goal.get(field_name):
                model["unknown"].append({
                    "item_id": goal["item_id"],
                    "type": "gap",
                    "text": f"{label} for goal: {goal['text']}",
                    "status": EvidenceStatus.UNKNOWN,
                })
    return model


def synthesis_context(user_id):
    """Items the session-end synthesis may validate, reject, update or
    close, with ids it can refer to."""
    rows = UserData.objects.filter(
        user_id=user_id, is_active=True, data_type__in=VALIDATABLE_TYPES,
    ).exclude(data_type=UserDataType.ENTITY_MEMORY).order_by("-updated_at")[:60]
    return [
        {
            "item_id": row.pk,
            "type": row.data_type,
            "key": row.key,
            "text": _text(_statement(row), 200),
            "status": row.evidence_status,
        }
        for row in rows
    ]


def initial_synthesis_pending(user_id):
    return UserProfile.objects.filter(
        user_id=user_id, initial_synthesis_offered_at__isnull=True,
    ).exists()


# --------------------------------------------------------------------------
# Session-end synthesis (§13)
# --------------------------------------------------------------------------

def _parse_due(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if isinstance(parsed, datetime) and timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed.isoformat()


def _confidence(value, default=None):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _owned_row(user_id, item_id):
    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        return None
    return UserData.objects.filter(
        pk=item_id, user_id=user_id, is_active=True, data_type__in=VALIDATABLE_TYPES,
    ).first()


def _apply_status_list(user_id, items, status, counts, counter):
    for item in items or []:
        if not isinstance(item, dict):
            continue
        row = _owned_row(user_id, item.get("item_id"))
        if row is None:
            continue
        aspect = _text(item.get("aspect"), 255) if row.data_type == UserDataType.GOAL_CHALLENGE else ""
        if set_evidence_status(
            row, status, changed_by=UserDataActor.SYSTEM,
            reason=f"session synthesis: {_text(item.get('comment'), 500)}", aspect=aspect,
        ):
            counts[counter] += 1


def apply_session_synthesis(user_id, synthesis, session=None):
    """Write one session's synthesis into the user model. Returns counts of
    what changed. Each part is independent: a bad item is skipped, not fatal."""
    counts = {
        "observations": 0, "hypotheses": 0, "validations": 0, "rejections": 0,
        "goals": 0, "progress": 0, "open_loops": 0, "closed_loops": 0, "facts": 0,
    }
    if not isinstance(synthesis, dict):
        return counts

    with user_data_change(
        source=UserDataSource.SESSION_SYNTHESIS, changed_by=UserDataActor.SYSTEM, session=session,
    ), transaction.atomic():
        for item in synthesis.get("new_facts") or []:
            if not isinstance(item, dict):
                continue
            try:
                counts["facts"] += int(add_entity_fact_if_new(
                    user_id, item.get("key"), item.get("value"), session=session,
                ))
            except Exception:
                logger.exception("Saving a session fact failed (user_id=%s)", user_id)

        for item in synthesis.get("observations") or []:
            if not isinstance(item, dict) or not item.get("statement"):
                continue
            key = _slug(item.get("key") or item["statement"])
            if not key:
                continue
            _, changed = record_value(
                user_id, UserDataType.OBSERVATION, key,
                {
                    "statement": _text(item["statement"]),
                    "domain": _text(item.get("domain"), 60),
                    "evidence": [_text(e, 200) for e in (item.get("evidence") or [])][:5],
                },
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
                evidence_status=EvidenceStatus.SUPPORTED,
                half_life_days=HYPOTHESIS_HALF_LIFE_DAYS,
            )
            counts["observations"] += int(changed)

        for item in synthesis.get("hypotheses") or []:
            if not isinstance(item, dict) or not item.get("statement"):
                continue
            key = _slug(item.get("key") or item["statement"])
            if not key:
                continue
            basis = item.get("basis") if item.get("basis") in BASIS_LAYERS else "conversation"
            _, changed = record_value(
                user_id, UserDataType.HYPOTHESIS, key,
                {
                    "statement": _text(item["statement"]),
                    "domain": _text(item.get("domain"), 60),
                    "evidence": [_text(e, 200) for e in (item.get("evidence") or [])][:5],
                    "basis": basis,
                },
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
                evidence_status=EvidenceStatus.HYPOTHESIS,
                layer=BASIS_LAYERS[basis],
                confidence=_confidence(item.get("confidence"), 0.5),
                half_life_days=HYPOTHESIS_HALF_LIFE_DAYS,
            )
            counts["hypotheses"] += int(changed)

        for item in synthesis.get("goal_changes") or []:
            if not isinstance(item, dict) or not item.get("goal"):
                continue
            key = _slug(item.get("key") or item["goal"])
            if not key:
                continue
            existing = UserData.objects.filter(
                user_id=user_id, data_type=UserDataType.GOAL_STATE, key=key,
            ).first()
            value = dict(existing.value) if existing and isinstance(existing.value, dict) else {}
            value["goal"] = _text(item["goal"])
            for field_name in ("point_a", "point_b", "user_barrier", "kaion_hypothesis"):
                if item.get(field_name):
                    value[field_name] = _text(item[field_name])
            value.setdefault("progress", [])
            _, changed = record_value(
                user_id, UserDataType.GOAL_STATE, key, value,
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
                evidence_status=(
                    EvidenceStatus.CONFIRMED if item.get("confirmed_by_user") else EvidenceStatus.SUPPORTED
                ),
                half_life_days=GOAL_HALF_LIFE_DAYS,
            )
            counts["goals"] += int(changed)

        for item in synthesis.get("progress") or []:
            if not isinstance(item, dict) or not item.get("note"):
                continue
            row = UserData.objects.filter(
                user_id=user_id, data_type=UserDataType.GOAL_STATE,
                key=_slug(item.get("goal_key")), is_active=True,
            ).first()
            if row is None:
                continue
            value = dict(row.value) if isinstance(row.value, dict) else {}
            progress = list(value.get("progress") or [])
            progress.append({"date": timezone.now().date().isoformat(), "note": _text(item["note"])})
            value["progress"] = progress[-MAX_PROGRESS_NOTES:]
            _, changed = record_value(
                user_id, UserDataType.GOAL_STATE, row.key, value,
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
            )
            counts["progress"] += int(changed)

        for item in synthesis.get("open_loops") or []:
            if not isinstance(item, dict) or not item.get("description"):
                continue
            kind = item.get("kind") if item.get("kind") in OPEN_LOOP_KINDS else "unresolved"
            key = _slug(item.get("key") or item["description"])
            if not key:
                continue
            _, changed = record_value(
                user_id, UserDataType.OPEN_LOOP, key,
                {
                    "description": _text(item["description"]),
                    "kind": kind,
                    "due_date": _parse_due(item.get("due_date")),
                    "salience": _confidence(item.get("salience"), 0.5),
                    "goal_key": _slug(item.get("goal_key")),
                },
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
                half_life_days=OPEN_LOOP_HALF_LIFE[kind],
            )
            counts["open_loops"] += int(changed)

        for item in synthesis.get("closed_open_loops") or []:
            if not isinstance(item, dict):
                continue
            row = _owned_row(user_id, item.get("item_id"))
            if row is None or row.data_type != UserDataType.OPEN_LOOP:
                continue
            value = dict(row.value) if isinstance(row.value, dict) else {}
            value["outcome"] = _text(item.get("outcome"))
            row.value = value
            row.is_active = False
            row.version += 1
            row.last_changed_by = UserDataActor.SYSTEM
            row.save()
            _add_version(row, UserDataChangeType.ARCHIVED, UserDataActor.SYSTEM, "open loop closed")
            counts["closed_loops"] += 1

        # Validations and rejections last, so they also reach items this
        # same synthesis just touched.
        _apply_status_list(user_id, synthesis.get("validations"), EvidenceStatus.CONFIRMED, counts, "validations")
        _apply_status_list(user_id, synthesis.get("rejections"), EvidenceStatus.REJECTED, counts, "rejections")

        if synthesis.get("initial_synthesis_offered"):
            UserProfile.objects.filter(
                user_id=user_id, initial_synthesis_offered_at__isnull=True,
            ).update(initial_synthesis_offered_at=timezone.now())

    return counts
