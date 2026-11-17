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
from aiflow.core.managers.continuity import (
    DEFAULT_HALF_LIFE_DAYS,
    Candidate,
    decide_opening,
    follow_up_phase,
)
from aiflow.models import EvidenceStatus, UserData, UserDataType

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


def _summary_candidates(last_summary, previous_session_at):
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
            source="last_summary",
        )]
    kind = SUMMARY_OUTCOME_KINDS.get(outcome)
    if not kind:
        return []
    text = _tag(last_summary, "future_commitment") if outcome == "B" else _tag(last_summary, "text")
    return [Candidate(
        key=f"summary:{outcome}", kind=kind, text=text, status="confirmed",
        confidence=confidence, salience=0.6, goal_relevance=0.5,
        created_at=created_at, source="last_summary",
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


def _model_candidates(model):
    goal_keys = {item.get("key") for item in model["validated"] + model["provisional"]
                 if item.get("type") == "goal_state"}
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
        ))
    for item in model["validated"] + model["provisional"]:
        if item.get("type") != "goal_state":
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
        ))
    return candidates


# Entity facts that describe a habit or routine (L2: habits as topic starters).
HABIT_KEYS = (
    "lifestyle.habits", "lifestyle.routines", "lifestyle.physical_activity",
    "lifestyle.sleep", "lifestyle.diet", "interests.recent",
)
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
            ))
        else:
            # No created_at: a check-in does not fade with the fact's age.
            candidates.append(Candidate(
                key=f"routine:{row.pk}", kind="routine", text=f"{label}: {text}",
                status=row.evidence_status or "confirmed", confidence=row.confidence,
                salience=0.4, item_id=row.pk, source="habit",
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
                          new_user=False, now=None, session_key=None):
    """Everything the opening and the conversation need from the user model.
    Never raises: a failure falls back to a neutral opening."""
    now = now or timezone.now()
    context = {
        "model": {"validated": [], "provisional": [], "open_loops": [], "rejected": [], "unknown": [],
                  "stale": []},
        "opening": {"strategy": "neutral", "thread": None, "gate_reason": "", "ranked": []},
        "rejected_entity_paths": [],
        "stale_entity_paths": [],
        "offer_initial_synthesis": False,
    }
    try:
        model = load_user_model(user_id, now=now)
        context["model"] = model
        context["rejected_entity_paths"] = rejected_entity_paths(user_id)
        context["stale_entity_paths"] = stale_entity_paths(user_id, now=now)
        context["offer_initial_synthesis"] = initial_synthesis_pending(user_id)

        if new_user:
            # First conversation: no history to follow up (§4).
            return context

        # This session's own decision is left out, so a reconnect keeps it.
        decisions = recent_opening_decisions(user_id, exclude_session_key=session_key)
        summary_candidates = _summary_candidates(last_summary, previous_session_at)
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
        )
        asked = _followed_up(decisions)
        _mark_followed_up(candidates, model, asked, now)
        decision = decide_opening(candidates, now)
        context["opening"] = {
            "strategy": decision.strategy,
            "thread": _thread(decision.thread),
            "gate_reason": decision.gate_reason,
            "ranked": [_thread(c) for c in decision.ranked[:5]],
        }
        logger.info(
            "Opening decision (user_id=%s strategy=%s score=%s gate=%s candidates=%s)",
            user_id, decision.strategy,
            decision.thread.score if decision.thread else None,
            decision.gate_reason, len(candidates),
        )
    except Exception:
        logger.exception("Session context failed, opening neutrally (user_id=%s)", user_id)
    return context
