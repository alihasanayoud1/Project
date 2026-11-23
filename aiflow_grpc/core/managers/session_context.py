"""Session initialization (Conversation Orchestration §7 / §8).

Before the opening message: load the user model, collect the threads that
could be followed up, score them and decide the opening strategy, so the
welcome prompt receives a decision instead of every memory it might use.
"""

import logging
import re
from datetime import datetime, timedelta

from django.utils import timezone

from aiflow.core.database.user_model import (
    initial_synthesis_pending,
    load_user_model,
    rejected_entity_paths,
    stale_entity_paths,
)
from aiflow.core.database.sessions import recent_opening_decisions
from aiflow.core.database.user_data_definitions import user_data_definitions
from aiflow.core.managers.continuity import (
    DEFAULT_HALF_LIFE_DAYS,
    Candidate,
    decide_opening,
    follow_up_phase,
    naturalness_gate,
)
from aiflow.core.managers.measured_profile import (
    activity_candidates,
    body_candidates,
    gap_topics,
)
from aiflow.models import (
    EvidenceStatus,
    KpiResult,
    SessionTopic,
    UserData,
    UserDataType,
    UserEntityMemory,
)
from aiflow.workflow.preferences import speaking_from_entities

logger = logging.getLogger(__name__)

# Summary outcome (summary_prompt.py) → open-loop kind, for sessions closed
# before the synthesis existed or where it failed.
SUMMARY_OUTCOME_KINDS = {
    "B": "commitment",   # inner-world action the user committed to
    "F": "unresolved",   # conversation dropped off before its end
}


def _parse_dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed


def _tag(raw, name):
    match = re.search(rf"<{name}>(.*?)</{name}>", raw or "", re.DOTALL | re.IGNORECASE)
    return " ".join(match.group(1).split()) if match else ""


def _summary_candidates(last_summary, previous_session_at, topics=()):
    """The last session's summary as a candidate, so continuity keeps
    working for history written before session synthesis."""
    if not isinstance(last_summary, str) or not last_summary.strip():
        return []
    outcome = (_tag(last_summary, "outcome") or "A").upper()[:1]
    created_at = _parse_dt(previous_session_at)
    try:
        confidence = float(_tag(last_summary, "confidence") or 0.6)
    except ValueError:
        confidence = 0.6

    if outcome == "E":
        # A lasting situation (grief, divorce…): context, never an opener.
        topic = _tag(last_summary, "lasting_topic") or _tag(last_summary, "text")
        return [Candidate(
            key="summary:lasting", kind="unresolved", text=topic, status="confirmed",
            confidence=confidence, salience=0.9, created_at=created_at, sensitive=True,
            source="last_summary", topics=tuple(topics),
        )]
    kind = SUMMARY_OUTCOME_KINDS.get(outcome)
    if not kind:
        return []
    text = _tag(last_summary, "future_commitment") if outcome == "B" else _tag(last_summary, "text")
    return [Candidate(
        key=f"summary:{outcome}", kind=kind, text=text, status="confirmed",
        confidence=confidence, salience=0.6, goal_relevance=0.5,
        created_at=created_at, source="last_summary", topics=tuple(topics),
    )]


def _smart_event_candidates(smart_events):
    candidates = []
    for event in smart_events or []:
        if not isinstance(event, dict) or event.get("status") in ("cancelled", "completed"):
            continue
        payload = event.get("payload") or {}
        text = payload.get("raw") if isinstance(payload, dict) else str(payload)
        try:
            priority = int(event.get("priority") or 5)
        except (TypeError, ValueError):
            priority = 5
        candidates.append(Candidate(
            key=f"smart_event:{event.get('id')}",
            kind="event",
            text=text or event.get("event_type") or "",
            status="confirmed",
            salience=max(0.1, min(1.0, 1 - (priority - 1) / 9)),
            created_at=_parse_dt(event.get("created_at")),
            due_at=_parse_dt(event.get("execute_at")),
            already_surfaced=bool(event.get("already_surfaced")),
            source="smart_event",
        ))
    return candidates


def _topics(item):
    return (item["topic_id"],) if item.get("topic_id") else ()


def _model_candidates(model):
    goal_keys = {item.get("key") for item in model["validated"] + model["provisional"]
                 if item.get("type") == "goal_state" and item.get("goal_status", "active") == "active"}
    candidates = []
    for item in model["open_loops"]:
        candidates.append(Candidate(
            key=f"open_loop:{item['item_id']}",
            kind=item.get("kind") or "unresolved",
            text=item["text"],
            status=item["status"],
            confidence=item.get("confidence"),
            goal_relevance=1.0 if item.get("goal_key") in goal_keys else 0.5,
            salience=item.get("salience") if item.get("salience") is not None else 0.5,
            created_at=_parse_dt(item.get("created_at")),
            due_at=_parse_dt(item.get("due_date")),
            half_life_days=item.get("half_life_days"),
            item_id=item["item_id"],
            source="open_loop",
            topics=_topics(item),
        ))
    for item in model["validated"] + model["provisional"]:
        if item.get("type") != "goal_state" or item.get("goal_status", "active") != "active":
            # A reached goal stays in the model as a success, not a thread.
            continue
        candidates.append(Candidate(
            key=f"goal:{item['item_id']}",
            kind="goal",
            text=item["text"],
            status=item["status"],
            confidence=item.get("confidence"),
            goal_relevance=1.0,
            salience=0.7,
            created_at=_parse_dt(item.get("updated_at")),
            item_id=item["item_id"],
            source="goal_state",
            topics=_topics(item),
        ))
    return candidates


# Entity facts that describe a habit or routine (L2: habits as topic starters).
HABIT_KEYS = (
    "lifestyle.habits", "lifestyle.routines", "lifestyle.physical_activity",
    "lifestyle.sleep", "lifestyle.diet", "interests.recent",
)
# Taxonomy topics of each habit fact, for the avoid-topics filter.
HABIT_TOPICS = {
    "lifestyle.habits": ("lifestyle_daily_living",),
    "lifestyle.routines": ("lifestyle_daily_living",),
    "lifestyle.physical_activity": ("lifestyle_daily_living", "health"),
    "lifestyle.sleep": ("lifestyle_daily_living", "health"),
    "lifestyle.diet": ("lifestyle_daily_living", "health"),
    "interests.recent": ("leisure",),
}
# A habit set or changed within this many half-lives is followed up as a
# change ("habit"); after that, or once followed up, it is a recurring
# "routine" check-in.
HABIT_MAX_AGE_HALF_LIVES = 2
# Flow strategy L2.3: a habit or routine addressed in the last 48 hours (the
# user mentioned or changed it, or a session opened with it) is not raised.
HABIT_REST_HOURS = 48
# Flow strategy L5.1: when the last 48 hours of memory span several topic
# starter layers, the last summary does not open the session.
RECENT_MEMORY_HOURS = 48
RECENT_LAYERS_FOR_NEUTRAL = 2


def _value_text(value):
    if isinstance(value, dict):
        return ", ".join(_value_text(v) for v in value.values() if v not in (None, "", [], {}))
    if isinstance(value, (list, tuple)):
        return ", ".join(_value_text(v) for v in value if v not in (None, "", [], {}))
    return " ".join(str(value or "").split())


def _habit_openings(decisions):
    """item_id → (latest time a session opened with that habit, opened
    version keys), from earlier opening decisions."""
    opened = {}
    for decision in decisions or []:
        if not isinstance(decision, dict) or decision.get("strategy") != "continuity":
            continue
        thread = decision.get("thread") or {}
        key = str(thread.get("key") or "")
        if not key.startswith(("habit:", "routine:")):
            continue
        try:
            item_id = int(key.split(":")[1])
        except (IndexError, ValueError):
            continue
        decided_at = _parse_dt(decision.get("decided_at"))
        latest, keys = opened.get(item_id, (None, set()))
        if decided_at and (latest is None or decided_at > latest):
            latest = decided_at
        keys.add(key)
        opened[item_id] = (latest, keys)
    return opened


def _habit_candidates(user_id, now, decisions=None):
    """Habits and routines the user told KAION about (Flow strategy L2).

    A habit started or changed recently, not yet followed up for that change,
    is a "habit" candidate (how is it going?). Any other one is a recurring
    "routine" check-in. Either is skipped while it was addressed in the last
    HABIT_REST_HOURS: mentioned or changed by the user, or opened with."""
    change_window = timedelta(days=DEFAULT_HALF_LIFE_DAYS["habit"] * HABIT_MAX_AGE_HALF_LIVES)
    rest = timedelta(hours=HABIT_REST_HOURS)
    opened = _habit_openings(decisions)
    rows = UserData.objects.filter(
        user_id=user_id,
        data_type=UserDataType.ENTITY_MEMORY,
        key__in=HABIT_KEYS,
        is_active=True,
    ).exclude(evidence_status=EvidenceStatus.REJECTED)
    candidates = []
    for row in rows:
        text = _value_text(row.value)[:200]
        if not text:
            continue
        last_opened, opened_keys = opened.get(row.pk, (None, set()))
        addressed_at = max(t for t in (row.updated_at, last_opened) if t is not None) \
            if (row.updated_at or last_opened) else None
        if addressed_at is not None and now - addressed_at < rest:
            continue
        label = row.key.split(".", 1)[-1].replace("_", " ")
        change_key = f"habit:{row.pk}:v{row.version}"
        recent_change = row.updated_at is not None and now - row.updated_at <= change_window
        if recent_change and change_key not in opened_keys:
            candidates.append(Candidate(
                key=change_key, kind="habit", text=f"{label}: {text}",
                status=row.evidence_status or "confirmed", confidence=row.confidence,
                salience=0.5, created_at=row.updated_at, item_id=row.pk, source="habit",
                topics=HABIT_TOPICS.get(row.key, ()),
            ))
        else:
            # No created_at: a check-in does not fade with the fact's age.
            candidates.append(Candidate(
                key=f"routine:{row.pk}", kind="routine", text=f"{label}: {text}",
                status=row.evidence_status or "confirmed", confidence=row.confidence,
                salience=0.4, item_id=row.pk, source="habit",
                topics=HABIT_TOPICS.get(row.key, ()),
            ))
    return candidates


# Topic starter layer of an item updated recently (Flow strategy, Fig. 1).
def _item_layer(data_type, key):
    if data_type in (UserDataType.OBSERVATION, UserDataType.HYPOTHESIS, UserDataType.GOAL_CHALLENGE):
        return "L1"
    if data_type in (UserDataType.SMART_EVENT, UserDataType.OPEN_LOOP):
        return "L2"
    if data_type == UserDataType.ENTITY_MEMORY and key in HABIT_KEYS:
        return "L2"
    if data_type == UserDataType.KPI_RESULT:
        return "L3"
    return "L5"


def recent_memory_layers(user_id, now):
    """The topic starter layers the last RECENT_MEMORY_HOURS of memory touch."""
    since = now - timedelta(hours=RECENT_MEMORY_HOURS)
    rows = UserData.objects.filter(
        user_id=user_id, is_active=True, updated_at__gte=since,
    ).exclude(evidence_status=EvidenceStatus.REJECTED).values_list("data_type", "key")
    return {_item_layer(data_type, key) for data_type, key in rows}


KPI_DIMENSIONS = {
    "bilateral_brain_functioning": "bilateral brain functioning",
    "integrative_reasoning": "integrative reasoning",
    "grounded_mindset": "grounded mindset",
    "evolving_awareness": "evolving awareness",
    "movement_rest": "movement and rest",
}


def _nps_candidates(user_id, previous_session_at, now):
    """L3: NPS results calculated since the last conversation, when something
    changed (a dimension moved into or out of the desired range, or these are
    the first results)."""
    results = list(KpiResult.objects.filter(user_id=user_id).order_by("-calculation_date")[:2])
    if not results:
        return []
    latest = results[0]
    previous = results[1] if len(results) > 1 else None
    since = _parse_dt(previous_session_at)
    if since is not None and latest.calculation_date < since.date():
        return []
    changes = []
    for field, label in KPI_DIMENSIONS.items():
        blob = getattr(latest, field, None) or {}
        in_range = blob.get("inDesiredRange")
        if in_range is None or blob.get("status") == "insufficient_data":
            continue
        before = (getattr(previous, field, None) or {}).get("inDesiredRange") if previous else None
        if previous is None:
            continue
        if before is not None and before != in_range:
            changes.append(f"{label} {'moved into the healthy range' if in_range else 'became a development area'}")
    if previous is None:
        changes = ["the first NPS results are in"]
    if not changes:
        return []
    created = timezone.make_aware(datetime.combine(latest.calculation_date, datetime.min.time()))
    return [Candidate(
        key=f"nps:{latest.calculation_date.isoformat()}",
        kind="nps",
        text="New NPS results since the last conversation: " + "; ".join(changes) + ".",
        status="confirmed", salience=0.6, created_at=min(created, now), source="nps",
        topics=("brain_neuroplasticity",),
    )]


def avoid_topics(user_id):
    """Taxonomy topics the user asked KAION not to raise (speaking.avoid_topics)."""
    memory = UserEntityMemory.objects.filter(user_id=user_id).only("entities").first()
    if memory is None:
        return ()
    return tuple(speaking_from_entities(memory.entities).get("avoid_topics") or ())


def _last_session_topics(user_id, session_key=None):
    """Taxonomy topics of the user's latest earlier session (its summary is a
    candidate)."""
    rows = SessionTopic.objects.filter(session__user_id=user_id)
    if session_key:
        rows = rows.exclude(session__session_key=session_key)
    latest = rows.order_by("-session__created_at").values_list("session_id", flat=True).first()
    if latest is None:
        return ()
    return tuple(SessionTopic.objects.filter(session_id=latest).values_list("topic_id", flat=True))


# Flow strategy layers: when no thread is strong enough to lead (continuity),
# a fresh item from these layers still opens the session, in this order
# (L2 habits and app activity, L3 NPS, then the L3 profile topic, then L4).
LAYER_FALLBACK = (("L2", ("habit", "activity")), ("L3", ("nps",)), ("L4", ("body_signal",)))


def _layer_fallback(ranked, now, layers):
    for layer, kinds in layers:
        for candidate in ranked:
            if candidate.kind in kinds and not naturalness_gate(candidate, now):
                return layer, candidate
    return None, None


# L3.2: a gap in the profile is offered as a topic, at most once per this many
# hours, and only when nothing from memory is worth opening with.
PROFILE_TOPIC_REST_HOURS = 72


def _profile_topic_opening(snapshot, decisions, now):
    for decision in decisions or []:
        if not isinstance(decision, dict) or decision.get("strategy") != "profile_topic":
            continue
        decided_at = _parse_dt(decision.get("decided_at"))
        if decided_at and now - decided_at < timedelta(hours=PROFILE_TOPIC_REST_HOURS):
            return None
    topics = gap_topics(snapshot, limit=1)
    if not topics:
        return None
    return {
        "key": f"profile:{topics[0]['trait']}",
        "text": topics[0]["topic"],
        "kind": "profile",
        "source": "profile",
        "item_id": None,
        "score": None,
        "due_at": None,
        "factors": {},
    }


def _followed_up(decisions):
    """(key, phase) of every thread an earlier session opened with."""
    asked = set()
    for decision in decisions:
        if not isinstance(decision, dict) or decision.get("strategy") != "continuity":
            continue
        thread = decision.get("thread") or {}
        decided_at = _parse_dt(decision.get("decided_at"))
        if not thread.get("key") or decided_at is None:
            continue
        asked.add((thread["key"], follow_up_phase(_parse_dt(thread.get("due_at")), decided_at)))
    return asked


def _mark_followed_up(candidates, model, asked, now):
    """Stop a thread from opening another session once it has been asked.
    Smart events keep their own before/after tracking."""
    asked_items = set()
    for candidate in candidates:
        if candidate.source == "smart_event" or candidate.kind == "routine":
            continue
        if (candidate.key, follow_up_phase(candidate.due_at, now)) in asked:
            candidate.already_surfaced = True
            asked_items.add(candidate.item_id)
    for item in model["open_loops"]:
        if item["item_id"] in asked_items:
            item["followed_up"] = True


def _thread(candidate):
    if candidate is None:
        return None
    return {
        "key": candidate.key,
        "text": candidate.text,
        "kind": candidate.kind,
        "source": candidate.source,
        "item_id": candidate.item_id,
        "score": candidate.score,
        "due_at": candidate.due_at.isoformat() if candidate.due_at else None,
        "factors": candidate.factors,
    }


def build_session_context(user_id, *, smart_events=None, last_summary="", previous_session_at=None,
                          new_user=False, now=None, session_key=None, profile_snapshot=None):
    """Everything the opening and the conversation need from the user model.
    Never raises: a failure falls back to a neutral opening."""
    now = now or timezone.now()
    context = {
        "model": {"validated": [], "provisional": [], "open_loops": [], "rejected": [], "unknown": [],
                  "stale": [], "closed": [], "profile": []},
        "opening": {"strategy": "neutral", "thread": None, "gate_reason": "", "ranked": []},
        "rejected_entity_paths": [],
        "stale_entity_paths": [],
        "priority_rules": [],
        "offer_initial_synthesis": False,
    }
    try:
        model = load_user_model(user_id, now=now)
        context["model"] = model
        context["rejected_entity_paths"] = rejected_entity_paths(user_id)
        context["stale_entity_paths"] = stale_entity_paths(user_id, now=now)
        context["priority_rules"] = user_data_definitions()
        context["offer_initial_synthesis"] = initial_synthesis_pending(user_id)

        if new_user:
            # First conversation: no history to follow up (§4).
            return context

        # This session's own decision is left out, so a reconnect keeps it.
        decisions = recent_opening_decisions(user_id, exclude_session_key=session_key)
        avoid = avoid_topics(user_id)
        summary_candidates = _summary_candidates(
            last_summary, previous_session_at,
            topics=_last_session_topics(user_id, session_key) if avoid else (),
        )
        layers = recent_memory_layers(user_id, now)
        if summary_candidates and len(layers) >= RECENT_LAYERS_FOR_NEUTRAL:
            # L5.1: recent memory spans several layers, so the last summary
            # does not pick the opening; the other layers still can.
            logger.info(
                "Last summary left out of the opening: last %sh touch layers %s (user_id=%s)",
                RECENT_MEMORY_HOURS, sorted(layers), user_id,
            )
            summary_candidates = []
        candidates = (
            _model_candidates(model)
            + _smart_event_candidates(smart_events)
            + summary_candidates
            + _habit_candidates(user_id, now, decisions)
            + _nps_candidates(user_id, previous_session_at, now)
            + activity_candidates(profile_snapshot, previous_session_at, now)
            + body_candidates(profile_snapshot, now)
        )
        asked = _followed_up(decisions)
        _mark_followed_up(candidates, model, asked, now)
        decision = decide_opening(candidates, now, avoid_topics=avoid)
        context["opening"] = {
            "strategy": decision.strategy,
            "thread": _thread(decision.thread),
            "gate_reason": decision.gate_reason,
            "ranked": [_thread(c) for c in decision.ranked[:5]],
        }
        open_layers = decision.strategy == "neutral" or (
            decision.strategy == "context_available" and decision.thread is not None
            and any(decision.thread.kind in kinds for _, kinds in LAYER_FALLBACK)
        )
        if open_layers:
            layer, fallback = _layer_fallback(decision.ranked, now, LAYER_FALLBACK[:2])
            topic = None
            if fallback is None and profile_snapshot:
                # L3: a topic that would fill a gap in the profile (never named as such).
                topic = _profile_topic_opening(profile_snapshot, decisions, now)
            if fallback is None and topic is None:
                layer, fallback = _layer_fallback(decision.ranked, now, LAYER_FALLBACK[2:])
            if fallback is not None:
                context["opening"].update(
                    strategy="continuity", thread=_thread(fallback), gate_reason=f"layer_fallback_{layer}",
                )
            elif topic is not None:
                context["opening"].update(strategy="profile_topic", thread=topic, gate_reason="")
        logger.info(
            "Opening decision (user_id=%s strategy=%s score=%s gate=%s candidates=%s)",
            user_id, context["opening"]["strategy"],
            (context["opening"]["thread"] or {}).get("score"),
            context["opening"]["gate_reason"], len(candidates),
        )
    except Exception:
        logger.exception("Session context failed, opening neutrally (user_id=%s)", user_id)
    return context
