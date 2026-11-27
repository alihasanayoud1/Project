"""Emotional change and follow-up judgments for a closed session.

Two model calls. Emotional change is stored as session_emotional_change.
Follow-up judgments are stored as session_follow_up.
Where the values are used is not decided. They are not loaded into the next session.
"""

import json
import logging
import os

from aiflow.workflow.prompts.base.session_outcome_prompt import (
    EMOTIONAL_CHANGE_PROMPT,
    FOLLOW_UP_PROMPT,
)

logger = logging.getLogger(__name__)

INSUFFICIENT = "Insufficient information"
NOT_APPLICABLE = "Not applicable to current conversation"
CONFIDENCE_MIN = 0.6

EMOTIONAL_CHANGE_LABELS = (
    "More distressed",
    "Unchanged",
    "Better regulated",
    INSUFFICIENT,
)

EMOTIONAL_CHANGE_REQUIRED = (
    "emotional_change",
    "emotional_change_confidence",
    "emotional_change_source_quote",
)

EMOTIONAL_CHANGE_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "session_emotional_change",
        "strict": False,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "emotional_change": {"type": "string", "enum": list(EMOTIONAL_CHANGE_LABELS)},
                "emotional_change_confidence": {"type": "number"},
                "emotional_change_source_quote": {"type": "string"},
            },
            "required": list(EMOTIONAL_CHANGE_REQUIRED),
        },
    },
}

DECISION_LABELS = (
    "No direction or decision",
    "Options or general direction identified",
    "Clear decision and realistic next step",
    INSUFFICIENT,
    NOT_APPLICABLE,
)
COPING_LABELS = (
    "No suitable coping response",
    "Strategy identified",
    "Prepared and confident to use the strategy",
    INSUFFICIENT,
    NOT_APPLICABLE,
)
INTERPERSONAL_LABELS = (
    "Still reactive or unprepared",
    "Some preparation",
    "Ready for a constructive conversation",
    INSUFFICIENT,
    NOT_APPLICABLE,
)
READINESS_LABELS = (
    "Resistant or unwilling",
    "Considering change",
    "Willing and motivated to change",
    INSUFFICIENT,
    NOT_APPLICABLE,
)

# label key, allowed labels. Quote key is "{label}_source_quote".
# Confidence key is "{label}_confidence".
FOLLOW_UP_FIELDS = (
    ("decision_action_readiness", DECISION_LABELS),
    ("coping_readiness", COPING_LABELS),
    ("interpersonal_readiness", INTERPERSONAL_LABELS),
    ("readiness_willingness_change", READINESS_LABELS),
)


def _confidence_key(label):
    return f"{label}_confidence"


def _quote_key(label):
    return f"{label}_source_quote"


def _follow_up_schema():
    properties = {}
    required = []
    for label, allowed in FOLLOW_UP_FIELDS:
        properties[label] = {"type": "string", "enum": list(allowed)}
        properties[_confidence_key(label)] = {"type": "number"}
        properties[_quote_key(label)] = {"type": "string"}
        required.extend([label, _confidence_key(label), _quote_key(label)])
    return properties, required


_FOLLOW_UP_PROPERTIES, FOLLOW_UP_REQUIRED = _follow_up_schema()

FOLLOW_UP_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "session_follow_up",
        "strict": False,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": _FOLLOW_UP_PROPERTIES,
            "required": FOLLOW_UP_REQUIRED,
        },
    },
}


def _client():
    from aiflow.workflow.agents.llm_batching import OPENAI_CLIENT

    return OPENAI_CLIENT


def _confidence(value):
    """A number clamped to 0..1. Anything else, including a bool, is 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    if value != value:
        return 0.0
    if value < 0:
        return 0.0
    if value > 1:
        return 1.0
    return float(value)


def _quote(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _clean_label(value):
    if not isinstance(value, str):
        return ""
    return value.strip()


def _label(value, confidence, allowed):
    label = _clean_label(value)
    if label not in allowed:
        label = INSUFFICIENT
    if confidence < CONFIDENCE_MIN:
        label = INSUFFICIENT
    return label


def _transcript(messages):
    """Drop the synthetic opening turn, same as session close."""
    parts = []
    for msg in list(messages or [])[1:]:
        if not isinstance(msg, dict):
            continue
        user_text = msg.get("user_text") or ""
        assistant_text = msg.get("assistant_text") or ""
        if not isinstance(user_text, str):
            user_text = str(user_text)
        if not isinstance(assistant_text, str):
            assistant_text = str(assistant_text)
        parts.append(f"User: {user_text}\nAssistant: {assistant_text}")
    return "\n\n".join(parts)


def _analyze(messages, model, *, prompt, response_format, normalise, empty_log, failure_log, shape_log):
    """One direct call. None when the transcript is empty or the call fails."""
    transcript = _transcript(messages)
    if not transcript.strip():
        logger.info(empty_log)
        return None

    model_name = os.getenv("MODEL") if model is None else model

    try:
        response = _client().chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": "TRANSCRIPT:\n" + transcript},
            ],
            response_format=response_format,
        )
        content = response.choices[0].message.content
        raw = json.loads(content or "")
    except Exception:
        logger.exception(failure_log)
        return None
    if not isinstance(raw, dict):
        logger.warning(shape_log)
        return None
    return normalise(raw)


def _stored(session, field_name):
    from aiflow.models import UserSession

    stored = (
        UserSession.objects.filter(pk=session.pk)
        .values_list(field_name, flat=True)
        .first()
    )
    if isinstance(stored, dict):
        return stored
    return {}


def _save_field(
    session,
    messages,
    model,
    *,
    field_name,
    already_stored,
    analyze,
    skip_log,
    miss_log,
    saved_log,
):
    """Write one JSON field. None leaves the row unchanged."""
    from aiflow.models import UserSession

    stored = _stored(session, field_name)
    if already_stored(stored):
        logger.info(skip_log, session.session_key)
        return None

    result = analyze(messages, model=model)
    if result is None:
        return None

    updated = UserSession.objects.filter(pk=session.pk).update(**{field_name: result})
    if not updated:
        logger.warning(miss_log, session.session_key)
        return None
    setattr(session, field_name, result)
    logger.info(saved_log, session.session_key)
    return result


def normalise_emotional_change(raw):
    """Apply the label and confidence rules to one emotional-change payload."""
    confidence = _confidence(raw.get("emotional_change_confidence"))
    return {
        "emotional_change": _label(raw.get("emotional_change"), confidence, EMOTIONAL_CHANGE_LABELS),
        "emotional_change_confidence": confidence,
        "emotional_change_source_quote": _quote(raw.get("emotional_change_source_quote")),
    }


def analyze_emotional_change(messages, model=None):
    """One direct call on the closed-session transcript.

    Returns the normalised fields, or None when the call fails.
    `model` overrides the MODEL environment value for this call.
    """
    return _analyze(
        messages,
        model,
        prompt=EMOTIONAL_CHANGE_PROMPT,
        response_format=EMOTIONAL_CHANGE_RESPONSE_FORMAT,
        normalise=normalise_emotional_change,
        empty_log="No transcript for emotional change",
        failure_log="Emotional change model call failed",
        shape_log="Emotional change response was not an object",
    )


def _emotional_change_stored(stored):
    return bool(str(stored.get("emotional_change") or "").strip())


def save_emotional_change(session, messages, model=None):
    """Write session_emotional_change. None leaves the row unchanged.

    A stored emotional_change skips the model call so close and idle
    do not both call the model.
    """
    return _save_field(
        session,
        messages,
        model,
        field_name="session_emotional_change",
        already_stored=_emotional_change_stored,
        analyze=analyze_emotional_change,
        skip_log="Emotional change already stored (session_key=%s)",
        miss_log="Emotional change was not saved (session_key=%s)",
        saved_log="Emotional change saved (session_key=%s)",
    )


def normalise_follow_up(raw):
    """Apply the label and confidence rules to one follow-up payload."""
    result = {}
    for label, allowed in FOLLOW_UP_FIELDS:
        confidence = _confidence(raw.get(_confidence_key(label)))
        result[label] = _label(raw.get(label), confidence, allowed)
        result[_confidence_key(label)] = confidence
        result[_quote_key(label)] = _quote(raw.get(_quote_key(label)))
    return result


def analyze_follow_up(messages, model=None):
    """One direct call on the closed-session transcript.

    Returns the normalised fields, or None when the call fails.
    `model` overrides the MODEL environment value for this call.
    """
    return _analyze(
        messages,
        model,
        prompt=FOLLOW_UP_PROMPT,
        response_format=FOLLOW_UP_RESPONSE_FORMAT,
        normalise=normalise_follow_up,
        empty_log="No transcript for session follow-up",
        failure_log="Session follow-up model call failed",
        shape_log="Session follow-up response was not an object",
    )


def _follow_up_stored(stored):
    for label, _allowed in FOLLOW_UP_FIELDS:
        if not str(stored.get(label) or "").strip():
            return False
    return True


def save_follow_up(session, messages, model=None):
    """Write session_follow_up. None leaves the row unchanged.

    Stored labels skip the model call so close and idle do not both call the model.
    """
    return _save_field(
        session,
        messages,
        model,
        field_name="session_follow_up",
        already_stored=_follow_up_stored,
        analyze=analyze_follow_up,
        skip_log="Session follow-up already stored (session_key=%s)",
        miss_log="Session follow-up was not saved (session_key=%s)",
        saved_log="Session follow-up saved (session_key=%s)",
    )


def save(session, messages, model=None):
    """Write both fields.

    Returns (emotional change result, follow-up result). None means that
    field was skipped or not written.
    A failure in one field leaves that field unchanged and the other still runs.
    """
    emotional = None
    follow_up = None
    try:
        emotional = save_emotional_change(session, messages, model=model)
    except Exception:
        logger.exception("Emotional change failed (session_key=%s)", session.session_key)
    try:
        follow_up = save_follow_up(session, messages, model=model)
    except Exception:
        logger.exception("Session follow-up failed (session_key=%s)", session.session_key)
    return emotional, follow_up
