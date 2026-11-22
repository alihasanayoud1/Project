"""Write completion and cancellation from the user's words.

The realtime model often replies and never calls update_smart_event_status.
This updates the pending event those words point at, and returns a line the
model can speak from. A blank plan saved in the same breath is filled from
the utterance so a later cancel still finds it.
"""

import re

from django.utils import timezone
from datetime import timedelta

from aiflow.core.managers.smart_event import (
    EventService,
    _payload_text,
    _recall_score,
    _recall_tokens,
    coerce_event_outcome,
    normalize_recurrence_key,
)
from aiflow.models import EventStatus, SmartEvent

# "I went to the gym. It actually stuck." / "The gym this morning is done."
_COMPLETE_RE = re.compile(
    r"\b("
    r"i went\b"
    r"|i did it"
    r"|i finished"
    r"|it actually stuck"
    r"|it stuck"
    r"|is done"
    r")\b",
    re.IGNORECASE,
)

# "Actually, cancel that." A bare "leave it" is not a cancel: people use it
# to end a topic they still want kept.
_CANCEL_RE = re.compile(
    r"\b("
    r"cancel(?:\s+(?:that|it|this))?"
    r"|don'?t bring it up"
    r"|do not bring it up"
    r"|don'?t remind me"
    r"|do not remind me"
    r"|i don'?t want to talk about"
    r"|i do not want to talk about"
    r")\b",
    re.IGNORECASE,
)

_PLAN_RE = re.compile(
    r"\b("
    r"appointment"
    r"|tomorrow"
    r"|tonight"
    r"|at \d"
    r"|i'm going to"
    r"|i am going to"
    r"|i have a"
    r")\b",
    re.IGNORECASE,
)

_utterances = {}


def set_user_utterance(user_id, text):
    """Remember this turn's words so a blank emit can still name the plan."""
    if user_id is None:
        return
    _utterances[str(user_id)] = (text or "").strip()


def current_user_utterance(user_id):
    if user_id is None:
        return ""
    return _utterances.get(str(user_id), "")


def _action(text):
    if _CANCEL_RE.search(text or ""):
        return "cancelled"
    if _COMPLETE_RE.search(text or ""):
        return "completed"
    return None


def _score(event, text):
    if not text:
        return 0
    return _recall_score(event, normalize_recurrence_key(text), _recall_tokens(text))


def _best_match(pending, text, context, action):
    """The pending plan the words point at, or None."""

    def ranked(source):
        scored = []
        for event in pending:
            scored.append((_score(event, source), event.created_at, event))
        scored.sort(key=lambda item: (item[0], item[1] or timezone.now()), reverse=True)
        return scored

    line_ranked = ranked(text)
    if line_ranked and line_ranked[0][0] >= 2:
        second = line_ranked[1][0] if len(line_ranked) > 1 else 0
        if second < line_ranked[0][0] or second < 2:
            return line_ranked[0][2]

    context_ranked = ranked(context or "")
    if context_ranked and context_ranked[0][0] >= 2:
        return context_ranked[0][2]

    if action == "cancelled" and len(pending) == 1:
        return pending[0]
    return None


def _outcome_clause(text):
    if "stuck" in (text or "").lower():
        return "stuck this time"
    return coerce_event_outcome(text)


def _recent_user_text(user, session_key):
    from aiflow.models import History

    rows = History.objects.filter(user=user)
    if session_key:
        rows = rows.filter(session__session_key=session_key)
    rows = list(rows.exclude(user_text="").order_by("-created_at")[:8])
    parts = []
    for row in reversed(rows):
        spoken = (row.user_text or "").strip()
        if spoken and spoken not in {"(session start)", "start_converation", "Hi Kaion"}:
            parts.append(spoken)
    return " ".join(parts)[-800:]


def _fill_blank_plan(user, text):
    """A plan emitted with no description keeps the utterance that named it."""
    spoken = (text or "").strip()
    if not spoken or not _PLAN_RE.search(spoken):
        return
    event = (
        SmartEvent.objects.filter(user=user, status=EventStatus.PENDING)
        .order_by("-created_at")
        .first()
    )
    if event is None or _payload_text(event.payload).strip():
        return
    if event.created_at < timezone.now() - timedelta(minutes=3):
        return
    event.payload = {"raw": spoken[:240]}
    event.save(update_fields=["payload", "updated_at"])


def apply_status_followthrough(user_id, text, context_text=None, session_key=None):
    """Mark the matching pending event completed or cancelled.

    Returns a context line for the model, or None when nothing was written.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    user = EventService._resolve_user(user_id)
    if user is None:
        return None

    _fill_blank_plan(user, text)
    action = _action(text)
    if action is None:
        return None

    pending = list(
        SmartEvent.objects.filter(user=user, status=EventStatus.PENDING).order_by("-created_at")[:12]
    )
    if not pending:
        return None

    context = (context_text or "").strip()
    if context.lower() in {"start_converation", "start_conversation", "hi kaion"}:
        context = ""
    history = _recent_user_text(user, session_key)
    if history and history not in context:
        context = f"{history} {context}".strip()
    event = _best_match(pending, text, context, action)
    if event is None:
        return None

    if action == "completed":
        outcome = None if (event.outcome or "").strip() and "stuck" not in text.lower() else _outcome_clause(text)
        EventService.update_status(event.id, "completed", text, outcome=outcome)
        followed = outcome or event.outcome or ""
        return (
            "[context, never mention this line] That plan is already marked completed. "
            f"What followed: {followed}. "
            "Say that out loud in your first sentence, then continue the chat. "
            "Do not go silent, do not announce saving, and do not create another event."
        )

    EventService.update_status(event.id, "cancelled", text)
    return (
        "[context, never mention this line] That plan is already cancelled. "
        "Say one short sentence that you are dropping it, out loud, then stay "
        "with whatever they talk about next. Do not go silent, do not bring it "
        "up again, and do not create another event."
    )
