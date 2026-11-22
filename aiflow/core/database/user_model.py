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
from collections import Counter
from datetime import datetime, timedelta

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
    UserSession,
    SessionStatus,
    UserDataEvidence,
    EvidenceStance,
)
from aiflow.workflow import entity_schema
from aiflow.core.managers.continuity import certainty
from aiflow.taxonomy import get_taxonomy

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
# An item leaves the realtime prompt once its weight, 0.5 ** (age / half-life),
# drops below this: after two half-lives (same rule as stale dynamic facts). It
# stays stored and comes back when it is updated.
MODEL_STALE_WEIGHT = 0.25
# An open loop this far gone (four half-lives) is archived by the nightly job.
OPEN_LOOP_ARCHIVE_WEIGHT = 0.0625
# After this many closed sessions with nothing known about what works for the
# user, "strengths and resources" is listed as an UNKNOWN gap to fill naturally.
STRENGTHS_GAP_AFTER_SESSIONS = 2
STRENGTH_DOMAIN = "strength"
OBJECTIVE_LINK_DOMAIN = "objective_link"
# Measured signals change quickly (a bad sleep week), so a link fades sooner
# than a pattern the user describes.
OBJECTIVE_LINK_HALF_LIFE_DAYS = 30
# Entity facts that count as knowing what works for the user.
STRENGTH_ENTITY_PREFIXES = ("resources.", "achievements.")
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


def _as_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed


def item_weight(row, now=None):
    """How current an item still is, 0-1: 0.5 ** (age / half-life). Age runs
    from the last update, or for an open loop with a date from that date (an
    upcoming one is fully current). No half-life means no decay, and a goal the
    user confirmed always stays."""
    now = now or timezone.now()
    half_life = row.half_life_days
    if not half_life or half_life <= 0:
        return 1.0
    if row.data_type == UserDataType.GOAL_STATE and row.evidence_status == EvidenceStatus.CONFIRMED:
        return 1.0
    value = row.value if isinstance(row.value, dict) else {}
    reference = row.updated_at
    if row.data_type == UserDataType.OPEN_LOOP:
        due = _as_datetime(value.get("due_date"))
        if due is not None:
            if due > now:
                return 1.0
            reference = max(due, row.updated_at) if row.updated_at else due
    if reference is None:
        return 1.0
    age_days = max(0.0, (now - reference).total_seconds() / 86400)
    return 0.5 ** (age_days / half_life)


def load_user_model(user_id, now=None):
    """The user model grouped the way the conversation uses it. Every
    state stays retrievable (§15); only rejected items are kept out of
    personalization by the caller. Items that have faded (MODEL_STALE_WEIGHT)
    go to "stale": kept, but not shown in the prompt or used for the opening.
    Order stays newest update first."""
    now = now or timezone.now()
    model = {"validated": [], "provisional": [], "open_loops": [], "rejected": [], "unknown": [],
             "stale": [], "closed": [], "profile": []}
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
                    "certainty": round(certainty(item["status"], item.get("confidence")), 3),
                    "key": row.key,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                }
                # A whole category the user rejected passes its status down
                # to items without their own, so they stay out of the prompt.
                if item["status"] == EvidenceStatus.REJECTED:
                    bucket = "rejected"
                elif item["status"] == EvidenceStatus.CONFIRMED:
                    bucket = "validated"
                else:
                    bucket = "provisional"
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
            "domain": value.get("domain") or "",
            "signals": value.get("signals") or [],
            "weight": round(item_weight(row, now), 3),
            "certainty": round(certainty(row.evidence_status, row.confidence), 3),
            "topic_id": value.get("topic_id") or "",
        }
        stale = (
            row.evidence_status != EvidenceStatus.REJECTED
            and entry["weight"] < MODEL_STALE_WEIGHT
        )
        if row.data_type == UserDataType.GOAL_STATE:
            entry.update({
                "point_a": _text(value.get("point_a")),
                "point_b": _text(value.get("point_b")),
                "user_barrier": _text(value.get("user_barrier")),
                "kaion_hypothesis": _text(value.get("kaion_hypothesis")),
                "last_progress": _text((value.get("progress") or [{}])[-1].get("note")),
                "goal_status": goal_status(value),
            })
            if not stale and entry["goal_status"] == "active":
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
        elif entry.get("goal_status") == "abandoned":
            # Dropped by the user: kept, never followed up or shown.
            model["closed"].append(entry)
        elif stale:
            model["stale"].append(entry)
        elif row.data_type == UserDataType.OPEN_LOOP:
            model["open_loops"].append(entry)
        elif entry["domain"] == "profile_trait" and row.evidence_status != EvidenceStatus.CONFIRMED:
            # From profiling, not yet confirmed by the user: its own section.
            model["profile"].append(entry)
        elif row.evidence_status == EvidenceStatus.CONFIRMED:
            model["validated"].append(entry)
        elif row.evidence_status == EvidenceStatus.UNKNOWN:
            model["unknown"].append(entry)
        else:
            model["provisional"].append(entry)

    # Open loops of a goal the user reached or dropped are not followed up.
    closed_goal_keys = {
        item.get("key") for bucket in ("validated", "provisional", "closed") for item in model[bucket]
        if item.get("type") == UserDataType.GOAL_STATE and item.get("goal_status") in CLOSED_GOAL_STATUSES
    }
    if closed_goal_keys:
        still_open = []
        for item in model["open_loops"]:
            (model["closed"] if item.get("goal_key") in closed_goal_keys else still_open).append(item)
        model["open_loops"] = still_open

    # The user's own words behind each conclusion (newest supporting quote).
    concluded = [
        item for bucket in ("validated", "provisional") for item in model[bucket]
        if item.get("type") in ("observation", "hypothesis", "goal_state")
    ]
    quotes = latest_quotes({item["item_id"] for item in concluded})
    timelines = pattern_timeline({item["item_id"] for item in concluded}, now)
    for item in concluded:
        if item["item_id"] in quotes:
            item["quote"] = quotes[item["item_id"]]
        # Only a pattern that changed over time gets a line (more or less often).
        text = trend_text(timelines.get(item["item_id"]))
        if text:
            item["trend"] = text

    # Dimensions that matter and are still missing (§15 UNKNOWN).
    if _strengths_unknown(user_id, model):
        model["unknown"].append({
            "item_id": None,
            "type": "gap",
            "text": "what works for the user: strengths, past successes, people who "
                    "support them, what helped before",
            "status": EvidenceStatus.UNKNOWN,
        })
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


def _strengths_unknown(user_id, model):
    """Nothing is known yet about what works for the user, and they have had
    enough sessions for it to be worth looking for."""
    for bucket in ("validated", "provisional"):
        if any(item.get("domain") == STRENGTH_DOMAIN for item in model.get(bucket) or []):
            return False
    keys = UserData.objects.filter(
        user_id=user_id, is_active=True, data_type=UserDataType.ENTITY_MEMORY,
    ).exclude(evidence_status=EvidenceStatus.REJECTED).values_list("key", flat=True)
    if any(str(key).startswith(STRENGTH_ENTITY_PREFIXES) for key in keys):
        return False
    closed = UserSession.objects.filter(
        user_id=user_id, status__in=[SessionStatus.INACTIVE, SessionStatus.FINISHED],
    ).count()
    return closed >= STRENGTHS_GAP_AFTER_SESSIONS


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
            **({"goal_status": goal_status(row.value)} if row.data_type == UserDataType.GOAL_STATE else {}),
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


# Valued taxonomy (Flow strategy): what kind of pattern an item is.
PATTERN_TYPES = {
    "recurring_theme", "behavioral_pattern", "cognitive_pattern", "emotional_response",
    "contradiction", "avoidance_pattern", "recurring_obstacle", "change_over_time",
}


def taxonomy_for_synthesis():
    """The taxonomy as a compact list for the synthesis prompt:
    "topic_id (label): subtopic_id, subtopic_id"."""
    try:
        taxonomy = get_taxonomy()
    except Exception:
        logger.exception("Taxonomy could not be loaded for the synthesis")
        return ""
    lines = []
    for topic in taxonomy.topics:
        subs = ", ".join(sub.id for sub in taxonomy.subtopics_of(topic.id))
        lines.append(f"{topic.id} ({topic.label})" + (f": {subs}" if subs else ""))
    return "\n".join(lines)


def topic_fields(item, with_pattern=True):
    """The taxonomy topic, subtopic and pattern type of a synthesis item,
    kept only when they are real ids. Returns only the fields that are valid."""
    fields = {}
    if not isinstance(item, dict):
        return fields
    try:
        taxonomy = get_taxonomy()
    except Exception:
        taxonomy = None
    topic_id = str(item.get("topic_id") or "").strip()
    if taxonomy is not None and topic_id and taxonomy.topic(topic_id):
        fields["topic_id"] = topic_id
        subtopic_id = str(item.get("subtopic_id") or "").strip()
        sub = taxonomy.subtopic(subtopic_id) if subtopic_id else None
        if sub is not None and sub.parent_id == topic_id:
            fields["subtopic_id"] = subtopic_id
    if with_pattern and item.get("pattern_type") in PATTERN_TYPES:
        fields["pattern_type"] = item["pattern_type"]
    return fields


MAX_EVIDENCE_PER_ITEM = 3
QUOTE_MAX = 300


def _norm_quote(text):
    """Lower case, letters and digits only, single spaces: a quote matches its
    turn even when punctuation or spacing differs."""
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())


def _turn_map(turns):
    """History id → the user's text, for this session's turns."""
    result = {}
    for turn in turns or []:
        try:
            result[int(turn.get("id"))] = turn.get("user_text") or ""
        except (TypeError, ValueError, AttributeError):
            continue
    return result


def checked_evidence(raw, turns_by_id):
    """The evidence items whose quote is really in the user's words of a turn
    of this session: [{history_id, quote, stance}]. Anything else (a
    paraphrase, KAION's words, a turn from elsewhere) is dropped."""
    checked = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        try:
            turn_id = int(item.get("turn_id"))
        except (TypeError, ValueError):
            continue
        quote = " ".join(str(item.get("quote") or "").split())[:QUOTE_MAX]
        needle = _norm_quote(quote)
        if turn_id not in turns_by_id or len(needle) < 3:
            continue
        if needle not in _norm_quote(turns_by_id[turn_id]):
            logger.info("Evidence quote not found in turn %s, dropped", turn_id)
            continue
        stance = EvidenceStance.CONTRADICTS if item.get("stance") == "contradicts" else EvidenceStance.SUPPORTS
        checked.append({"history_id": turn_id, "quote": quote, "stance": stance})
        if len(checked) >= MAX_EVIDENCE_PER_ITEM:
            break
    return checked


def evidence_texts(raw, checked):
    """What is kept in the item's own value: the checked quotes, or, for an
    older-style answer with plain strings, those strings as before."""
    if checked:
        return [e["quote"] for e in checked]
    return [_text(e, 200) for e in (raw or []) if isinstance(e, str)][:5]


def record_evidence(row, checked, session=None, topics=None):
    """Add checked quotes to an item, skipping ones it already has. topics:
    the taxonomy topic / subtopic the item showed up in this time."""
    topics = topics or {}
    if row is None or not checked:
        return 0
    added = 0
    for item in checked:
        exists = UserDataEvidence.objects.filter(
            user_data=row, history_id=item["history_id"], quote=item["quote"],
        ).exists()
        if exists:
            continue
        UserDataEvidence.objects.create(
            user_data=row, history_id=item["history_id"], quote=item["quote"],
            stance=item["stance"], session=session if isinstance(session, UserSession) else None,
            topic_id=topics.get("topic_id", ""), subtopic_id=topics.get("subtopic_id", ""),
        )
        added += 1
    return added


TREND_WINDOW_DAYS = 28


def pattern_timeline(item_ids, now=None):
    """item_id → how the pattern showed up over time, from its evidence:
    sessions, first / last seen, main topic, and a trend comparing the last
    TREND_WINDOW_DAYS with the window before. trend is "new", "rising",
    "fading" or "stable"."""
    now = now or timezone.now()
    window = timedelta(days=TREND_WINDOW_DAYS)
    rows = UserDataEvidence.objects.filter(user_data_id__in=list(item_ids or [])).values_list(
        "user_data_id", "session_id", "stance", "created_at", "topic_id",
    )
    data = {}
    for item_id, session_id, stance, created_at, topic_id in rows:
        d = data.setdefault(item_id, {"sessions": set(), "first": None, "last": None, "topics": Counter(),
                                      "recent": set(), "earlier": set(), "contra_recent": 0})
        if stance == EvidenceStance.CONTRADICTS:
            if created_at and now - created_at <= window:
                d["contra_recent"] += 1
            continue
        key = session_id or f"e{created_at}"
        d["sessions"].add(key)
        d["first"] = created_at if d["first"] is None or created_at < d["first"] else d["first"]
        d["last"] = created_at if d["last"] is None or created_at > d["last"] else d["last"]
        if topic_id:
            d["topics"][topic_id] += 1
        if created_at and now - created_at <= window:
            d["recent"].add(key)
        elif created_at and now - created_at <= 2 * window:
            d["earlier"].add(key)

    timelines = {}
    for item_id, d in data.items():
        if d["first"] is None:
            continue
        recent, earlier = len(d["recent"]), len(d["earlier"])
        if now - d["first"] <= window:
            trend = "new"
        elif recent >= earlier + 2:
            trend = "rising"
        elif (earlier >= 2 and recent * 2 <= earlier) or (d["contra_recent"] >= 2 and recent == 0):
            trend = "fading"
        else:
            trend = "stable"
        timelines[item_id] = {
            "sessions": len(d["sessions"]), "first_seen": d["first"], "last_seen": d["last"],
            "main_topic": d["topics"].most_common(1)[0][0] if d["topics"] else "",
            "recent_sessions": recent, "earlier_sessions": earlier, "trend": trend,
        }
    return timelines


def trend_text(timeline):
    """One prompt line for a pattern whose frequency changed, else ""."""
    if not timeline or timeline["trend"] not in ("rising", "fading"):
        return ""
    text = f"seen in {timeline['sessions']} sessions since {timeline['first_seen']:%B %Y}"
    if timeline["main_topic"]:
        try:
            topic = get_taxonomy().topic(timeline["main_topic"])
        except Exception:
            topic = None
        if topic:
            text += f", mostly about {topic.label.lower()}"
    text += "; more often in the last 4 weeks" if timeline["trend"] == "rising" else "; less often in the last 4 weeks"
    return text


def backfill_pattern_topics(session):
    """After the session is classified: evidence and items from it that the
    synthesis left without a taxonomy topic take the session's primary one."""
    from aiflow.models import SessionTopic

    primary = (
        SessionTopic.objects.filter(session=session, is_primary=True, subtopic_id="")
        .values_list("topic_id", flat=True).first()
    )
    if not primary:
        return 0
    evidence = UserDataEvidence.objects.filter(session=session, topic_id="")
    item_ids = set(evidence.values_list("user_data_id", flat=True))
    evidence.update(topic_id=primary)
    updated = 0
    with user_data_change(
        source=UserDataSource.SESSION_SYNTHESIS, changed_by=UserDataActor.SYSTEM, session=session,
    ):
        for row in UserData.objects.filter(pk__in=item_ids, is_active=True):
            value = row.value if isinstance(row.value, dict) else None
            if value is None or value.get("topic_id"):
                continue
            _, changed = record_value(
                row.user_id, row.data_type, row.key, {**value, "topic_id": primary},
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
            )
            updated += int(changed)
    return updated


def latest_quotes(item_ids):
    """item_id → the newest supporting quote, in one query."""
    quotes = {}
    if not item_ids:
        return quotes
    rows = (
        UserDataEvidence.objects.filter(user_data_id__in=item_ids, stance=EvidenceStance.SUPPORTS)
        .order_by("user_data_id", "-created_at")
        .values_list("user_data_id", "quote")
    )
    for item_id, quote in rows:
        quotes.setdefault(item_id, quote)
    return quotes


# A goal the user reached or dropped leaves goal follow-ups and the opening
# (retrieval hard filter). A reached goal stays in the model as a success.
GOAL_STATUSES = ("active", "achieved", "abandoned")
CLOSED_GOAL_STATUSES = ("achieved", "abandoned")


def _apply_goal_status(value, status):
    """Set value["status"] (and when it closed) from a stated status; anything
    else leaves the stored status as it is."""
    status = str(status or "").strip().lower()
    if status not in GOAL_STATUSES:
        return value
    if status in CLOSED_GOAL_STATUSES:
        if value.get("status") != status:
            value["closed_at"] = timezone.now().date().isoformat()
    else:
        value.pop("closed_at", None)
    value["status"] = status
    return value


def goal_status(value):
    status = (value or {}).get("status") if isinstance(value, dict) else None
    return status if status in GOAL_STATUSES else "active"


def write_goal_state(user_id, item, *, source, session=None, evidence_status=EvidenceStatus.SUPPORTED):
    """Create or update a goal_state from {key?, goal, point_a, point_b,
    user_barrier, kaion_hypothesis}. Empty fields keep their stored value.
    Returns (row, changed), or (None, False) for an empty goal."""
    if not isinstance(item, dict) or not item.get("goal"):
        return None, False
    key = _slug(item.get("key") or item["goal"])
    if not key:
        return None, False
    existing = UserData.objects.filter(
        user_id=user_id, data_type=UserDataType.GOAL_STATE, key=key,
    ).first()
    value = dict(existing.value) if existing and isinstance(existing.value, dict) else {}
    value["goal"] = _text(item["goal"])
    for field_name in ("point_a", "point_b", "user_barrier", "kaion_hypothesis"):
        if item.get(field_name):
            value[field_name] = _text(item[field_name])
    value.update(topic_fields(item, with_pattern=False))
    value.setdefault("progress", [])
    _apply_goal_status(value, item.get("status"))
    return record_value(
        user_id, UserDataType.GOAL_STATE, key, value,
        source=source, session=session, evidence_status=evidence_status,
        half_life_days=GOAL_HALF_LIFE_DAYS,
    )


def append_goal_progress(user_id, row, note, *, source, session=None, status=None):
    """Add a dated progress note to an existing goal_state row; status
    achieved / abandoned closes the goal, active reopens it."""
    value = dict(row.value) if isinstance(row.value, dict) else {}
    progress = list(value.get("progress") or [])
    progress.append({"date": timezone.now().date().isoformat(), "note": _text(note)})
    value["progress"] = progress[-MAX_PROGRESS_NOTES:]
    _apply_goal_status(value, status)
    return record_value(
        user_id, UserDataType.GOAL_STATE, row.key, value, source=source, session=session,
    )


def write_open_loop(user_id, item, *, source, session=None, evidence_status=None):
    """Create or update an open_loop from {key?, description, kind, due_date,
    salience, goal_key}. Returns (row, changed), or (None, False)."""
    if not isinstance(item, dict) or not item.get("description"):
        return None, False
    kind = item.get("kind") if item.get("kind") in OPEN_LOOP_KINDS else "unresolved"
    key = _slug(item.get("key") or item["description"])
    if not key:
        return None, False
    return record_value(
        user_id, UserDataType.OPEN_LOOP, key,
        {
            "description": _text(item["description"]),
            "kind": kind,
            "due_date": _parse_due(item.get("due_date")),
            "salience": _confidence(item.get("salience"), 0.5),
            "goal_key": _slug(item.get("goal_key")),
            **topic_fields(item, with_pattern=False),
        },
        source=source, session=session, evidence_status=evidence_status,
        half_life_days=OPEN_LOOP_HALF_LIFE[kind],
    )


def apply_session_synthesis(user_id, synthesis, session=None, turns=None):
    """Write one session's synthesis into the user model. Returns counts of
    what changed. Each part is independent: a bad item is skipped, not fatal.
    turns: this session's turns ({id, user_text}); evidence quotes are kept
    only when they are found in them."""
    turns_by_id = _turn_map(turns)
    counts = {
        "observations": 0, "hypotheses": 0, "validations": 0, "rejections": 0,
        "goals": 0, "progress": 0, "open_loops": 0, "closed_loops": 0, "facts": 0,
        "evidence": 0, "objective_links": 0,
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
            checked = checked_evidence(item.get("evidence"), turns_by_id)
            row, changed = record_value(
                user_id, UserDataType.OBSERVATION, key,
                {
                    "statement": _text(item["statement"]),
                    "domain": _text(item.get("domain"), 60),
                    "evidence": evidence_texts(item.get("evidence"), checked),
                    **topic_fields(item),
                },
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
                evidence_status=EvidenceStatus.SUPPORTED,
                half_life_days=HYPOTHESIS_HALF_LIFE_DAYS,
            )
            counts["observations"] += int(changed)
            counts["evidence"] += record_evidence(row, checked, session, topic_fields(item, False))

        for item in synthesis.get("hypotheses") or []:
            if not isinstance(item, dict) or not item.get("statement"):
                continue
            key = _slug(item.get("key") or item["statement"])
            if not key:
                continue
            basis = item.get("basis") if item.get("basis") in BASIS_LAYERS else "conversation"
            checked = checked_evidence(item.get("evidence"), turns_by_id)
            row, changed = record_value(
                user_id, UserDataType.HYPOTHESIS, key,
                {
                    "statement": _text(item["statement"]),
                    "domain": _text(item.get("domain"), 60),
                    "evidence": evidence_texts(item.get("evidence"), checked),
                    "basis": basis,
                    **topic_fields(item),
                },
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
                evidence_status=EvidenceStatus.HYPOTHESIS,
                layer=BASIS_LAYERS[basis],
                confidence=_confidence(item.get("confidence"), 0.5),
                half_life_days=HYPOTHESIS_HALF_LIFE_DAYS,
            )
            counts["hypotheses"] += int(changed)
            counts["evidence"] += record_evidence(row, checked, session, topic_fields(item, False))

        # Links between what the user said and measured data: working
        # hypotheses in the objective layer, with the user's words as evidence.
        for item in synthesis.get("objective_signal_links") or []:
            if isinstance(item, str):
                item = {"statement": item}
            if not isinstance(item, dict) or not item.get("statement"):
                continue
            key = _slug("objective_" + str(item.get("key") or item["statement"]))
            checked = checked_evidence(item.get("evidence"), turns_by_id)
            row, changed = record_value(
                user_id, UserDataType.HYPOTHESIS, key,
                {
                    "statement": _text(item["statement"]),
                    "domain": OBJECTIVE_LINK_DOMAIN,
                    "signals": [_text(s, 160) for s in (item.get("signals") or []) if isinstance(s, str)][:4],
                    "evidence": evidence_texts(item.get("evidence"), checked),
                    "basis": "objective",
                    **topic_fields(item, with_pattern=False),
                },
                source=UserDataSource.SESSION_SYNTHESIS, session=session,
                evidence_status=EvidenceStatus.HYPOTHESIS,
                layer=UserModelLayer.OBJECTIVE,
                confidence=_confidence(item.get("confidence"), 0.5),
                half_life_days=OBJECTIVE_LINK_HALF_LIFE_DAYS,
            )
            counts["objective_links"] += int(changed)
            counts["evidence"] += record_evidence(row, checked, session, topic_fields(item, False))

        for item in synthesis.get("goal_changes") or []:
            row, changed = write_goal_state(
                user_id, item, source=UserDataSource.SESSION_SYNTHESIS, session=session,
                evidence_status=(
                    EvidenceStatus.CONFIRMED
                    if isinstance(item, dict) and item.get("confirmed_by_user")
                    else EvidenceStatus.SUPPORTED
                ),
            )
            counts["goals"] += int(changed)
            if isinstance(item, dict):
                counts["evidence"] += record_evidence(
                    row, checked_evidence(item.get("evidence"), turns_by_id), session,
                    topic_fields(item, False),
                )

        for item in synthesis.get("progress") or []:
            if not isinstance(item, dict) or not item.get("note"):
                continue
            row = UserData.objects.filter(
                user_id=user_id, data_type=UserDataType.GOAL_STATE,
                key=_slug(item.get("goal_key")), is_active=True,
            ).first()
            if row is None:
                continue
            _, changed = append_goal_progress(
                user_id, row, item["note"], source=UserDataSource.SESSION_SYNTHESIS, session=session,
                status=item.get("status"),
            )
            counts["progress"] += int(changed)

        for item in synthesis.get("open_loops") or []:
            _, changed = write_open_loop(
                user_id, item, source=UserDataSource.SESSION_SYNTHESIS, session=session,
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


# --------------------------------------------------------------------------
# Written during the conversation (add_user_data tool)
# --------------------------------------------------------------------------

# Kinds the agent may open itself. A plan with a time is a smart_event.
STATED_OPEN_LOOP_KINDS = {"commitment", "experiment", "unresolved"}


def _session_obj(user_id, session):
    if session is None or isinstance(session, UserSession):
        return session
    return UserSession.objects.filter(session_key=session, user_id=user_id).first()


def add_stated_model_item(user_id, data_type, *, value, point_a="", point_b="", barrier="",
                          kind="", item_id=None, session=None):
    """Save what the user said in this turn, so the model is current before the
    session ends. The session-end synthesis sees these items with their keys and
    updates them rather than adding copies.

    goal_state  value = the goal; point_a / point_b / barrier when stated.
                A goal the user states is confirmed.
    open_loop   value = what is open; kind = commitment | experiment | unresolved.
    progress    value = the note; item_id = the goal it belongs to; kind
                achieved | abandoned when the user reached or dropped the goal.
    """
    value = _text(value)
    if not value:
        return {"success": False, "reason": "invalid_value"}
    session = _session_obj(user_id, session)

    with user_data_change(
        source=UserDataSource.MEMORY_EXTRACTOR, changed_by=UserDataActor.USER, session=session,
    ), transaction.atomic():
        if data_type == UserDataType.GOAL_STATE:
            row, changed = write_goal_state(
                user_id,
                {"goal": value, "point_a": point_a, "point_b": point_b, "user_barrier": barrier},
                source=UserDataSource.MEMORY_EXTRACTOR, session=session,
                evidence_status=EvidenceStatus.CONFIRMED,
            )
        elif data_type == UserDataType.OPEN_LOOP:
            kind = (kind or "").strip().lower()
            if kind not in STATED_OPEN_LOOP_KINDS:
                return {"success": False, "reason": "invalid_kind"}
            row, changed = write_open_loop(
                user_id, {"description": value, "kind": kind},
                source=UserDataSource.MEMORY_EXTRACTOR, session=session,
            )
        elif data_type == "progress":
            goal = _owned_row(user_id, item_id)
            if goal is None or goal.data_type != UserDataType.GOAL_STATE or not goal.is_active:
                return {"success": False, "reason": "goal_not_found"}
            status = (kind or "").strip().lower()
            row, changed = append_goal_progress(
                user_id, goal, value, source=UserDataSource.MEMORY_EXTRACTOR, session=session,
                status=status if status in GOAL_STATUSES else None,
            )
        else:
            return {"success": False, "reason": "unsupported_data_type"}

    if row is None:
        return {"success": False, "reason": "invalid_value"}
    return {
        "success": True, "changed": bool(changed), "item_id": row.pk,
        "type": row.data_type, "key": row.key, "version": row.version,
    }



# Patterns KAION notices in the turn (Master decision loop: the model is
# updated during the session, not only at its end). They stay provisional
# until the user confirms them, and at most this many are added per session.
IN_SESSION_PATTERN_TYPES = (UserDataType.OBSERVATION, UserDataType.HYPOTHESIS)
MAX_IN_SESSION_PATTERNS = 5
PATTERN_DOMAINS = {
    "cognition", "emotion", "behavior", "relationships", "movement", "sleep",
    "habits", "work", "strength", "other",
}


def add_in_session_pattern(user_id, data_type, *, value, quote, domain="", session=None):
    """An observation or hypothesis KAION noticed in this conversation, with the
    user's own words behind it. The quote is kept now and tied to its turn when
    the session ends (bind_pending_evidence); a quote that is not found in the
    user's words is dropped then."""
    if data_type not in IN_SESSION_PATTERN_TYPES:
        return {"success": False, "reason": "unsupported_data_type"}
    value = _text(value)
    if not value:
        return {"success": False, "reason": "invalid_value"}
    quote = " ".join(str(quote or "").split())[:QUOTE_MAX]
    if len(_norm_quote(quote)) < 3:
        return {"success": False, "reason": "quote_required"}
    key = _slug(value)
    if not key:
        return {"success": False, "reason": "invalid_value"}
    session = _session_obj(user_id, session)

    existing = UserData.objects.filter(user_id=user_id, data_type=data_type, key=key).first()
    if existing is not None and existing.evidence_status == EvidenceStatus.REJECTED:
        return {"success": False, "reason": "rejected_by_user"}
    if session is not None and existing is None:
        added = UserData.objects.filter(
            user_id=user_id, data_type__in=IN_SESSION_PATTERN_TYPES, session=session,
            source=UserDataSource.MEMORY_EXTRACTOR,
        ).count()
        if added >= MAX_IN_SESSION_PATTERNS:
            return {"success": False, "reason": "session_limit_reached"}

    domain = str(domain or "").strip().lower()
    domain = domain if domain in PATTERN_DOMAINS else "other"
    value_blob = {"statement": value, "domain": domain, "evidence": [quote]}
    if existing is not None and isinstance(existing.value, dict):
        value_blob = {**existing.value, "statement": value, "domain": domain,
                      "evidence": (list(existing.value.get("evidence") or []) + [quote])[-5:]}
    extra = {}
    if data_type == UserDataType.HYPOTHESIS:
        value_blob.setdefault("basis", "conversation")
        extra = {"layer": BASIS_LAYERS["conversation"], "confidence": 0.5}
    with user_data_change(
        source=UserDataSource.MEMORY_EXTRACTOR, changed_by=UserDataActor.SYSTEM, session=session,
    ), transaction.atomic():
        row, changed = record_value(
            user_id, data_type, key, value_blob,
            source=UserDataSource.MEMORY_EXTRACTOR, session=session,
            evidence_status=(EvidenceStatus.SUPPORTED if data_type == UserDataType.OBSERVATION
                             else EvidenceStatus.HYPOTHESIS),
            half_life_days=HYPOTHESIS_HALF_LIFE_DAYS, **extra,
        )
        if row is not None and not UserDataEvidence.objects.filter(
            user_data=row, session=session, quote=quote,
        ).exists():
            UserDataEvidence.objects.create(
                user_data=row, history=None, session=session, quote=quote,
                stance=EvidenceStance.SUPPORTS,
            )
    if row is None:
        return {"success": False, "reason": "invalid_value"}
    return {
        "success": True, "changed": bool(changed), "item_id": row.pk,
        "type": row.data_type, "key": row.key, "version": row.version,
    }


def bind_pending_evidence(session, turns):
    """At session end: each quote saved during the conversation gets the turn
    it was said in, or is removed when it is not in the user's words.
    Returns (bound, dropped)."""
    if not isinstance(session, UserSession):
        return 0, 0
    turns_by_id = sorted(_turn_map(turns).items())
    bound = dropped = 0
    for evidence in UserDataEvidence.objects.filter(session=session, history__isnull=True):
        needle = _norm_quote(evidence.quote)
        match = next((turn_id for turn_id, text in turns_by_id if needle and needle in _norm_quote(text)), None)
        if match is None:
            evidence.delete()
            dropped += 1
        else:
            evidence.history_id = match
            evidence.save(update_fields=["history"])
            bound += 1
    if bound or dropped:
        logger.info("In-session quotes: %s bound, %s dropped (session_key=%s)", bound, dropped, session.session_key)
    return bound, dropped


def archive_expired_open_loops(now=None):
    """Archive open loops that faded away (OPEN_LOOP_ARCHIVE_WEIGHT): a past
    interview, a commitment from months ago. Archived, not deleted: the row and
    its history stay, and a version records why. Returns how many."""
    now = now or timezone.now()
    archived = 0
    rows = UserData.objects.filter(is_active=True, data_type=UserDataType.OPEN_LOOP)
    for row in rows.iterator():
        if item_weight(row, now) >= OPEN_LOOP_ARCHIVE_WEIGHT:
            continue
        with transaction.atomic():
            row.is_active = False
            row.version += 1
            row.last_changed_by = UserDataActor.SYSTEM
            row.save(update_fields=["is_active", "version", "last_changed_by", "updated_at"])
            _add_version(row, UserDataChangeType.ARCHIVED, UserDataActor.SYSTEM, "open loop expired")
        archived += 1
    return archived
