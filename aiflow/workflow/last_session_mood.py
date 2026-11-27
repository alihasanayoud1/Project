"""Last session mood.

Stored on the closed session under the sheet technical labels:
start_mood_context, end_mood_context, start_mood_evidence_source_quote,
end_mood_evidence_source_quote, plus a confidence from 0 to 1 for each label.
How and where those values are used is not decided.
"""

import json
import logging
import os

logger = logging.getLogger(__name__)

MOOD_LABELS = (
    "Positive",
    "Neutral",
    "Negative/distressed",
    "Mixed",
    "Unclear",
)
UNCLEAR = "Unclear"
CONFIDENCE_MIN = 0.6

# Prompt text is flush-left: leading spaces would be sent to the model.
SYSTEM_PROMPT = """\
Label the mood of the user at the start of this closed session and at the end.
The assistant side of the transcript is context only.

Return one JSON object with these keys:
start_mood_context
start_mood_confidence
start_mood_evidence_source_quote
end_mood_context
end_mood_confidence
end_mood_evidence_source_quote

Each mood label must be exactly one of:
Positive
Neutral
Negative/distressed
Mixed
Unclear

start_mood_context is the broad emotional state at the beginning of the session.
end_mood_context is the broad emotional state at the end of the session.
Each confidence is a number from 0 to 1.
Each quote is the line or lines from the transcript that the label is based on.
Use Unclear when the transcript does not show the mood.
"""

RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "last_session_mood",
        "strict": False,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "start_mood_context": {"type": "string", "enum": list(MOOD_LABELS)},
                "start_mood_confidence": {"type": "number"},
                "start_mood_evidence_source_quote": {"type": "string"},
                "end_mood_context": {"type": "string", "enum": list(MOOD_LABELS)},
                "end_mood_confidence": {"type": "number"},
                "end_mood_evidence_source_quote": {"type": "string"},
            },
            "required": [
                "start_mood_context",
                "start_mood_confidence",
                "start_mood_evidence_source_quote",
                "end_mood_context",
                "end_mood_confidence",
                "end_mood_evidence_source_quote",
            ],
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


def _label(value, confidence):
    label = _clean_label(value)
    if label not in MOOD_LABELS:
        label = UNCLEAR
    if confidence < CONFIDENCE_MIN:
        label = UNCLEAR
    return label


def normalise(raw):
    """Apply the label and confidence rules to one model payload."""
    start_confidence = _confidence(raw.get("start_mood_confidence"))
    end_confidence = _confidence(raw.get("end_mood_confidence"))
    return {
        "start_mood_context": _label(raw.get("start_mood_context"), start_confidence),
        "start_mood_confidence": start_confidence,
        "start_mood_evidence_source_quote": _quote(raw.get("start_mood_evidence_source_quote")),
        "end_mood_context": _label(raw.get("end_mood_context"), end_confidence),
        "end_mood_confidence": end_confidence,
        "end_mood_evidence_source_quote": _quote(raw.get("end_mood_evidence_source_quote")),
    }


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


def analyze(messages, model=None):
    """One direct call on the closed-session transcript.

    Returns the normalised six fields, or None when the call fails.
    `model` overrides the MODEL environment value for this call.
    """
    transcript = _transcript(messages)
    if not transcript.strip():
        logger.info("No transcript for last session mood")
        return None

    model_name = os.getenv("MODEL") if model is None else model

    try:
        response = _client().chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": "TRANSCRIPT:\n" + transcript},
            ],
            response_format=RESPONSE_FORMAT,
        )
        content = response.choices[0].message.content
        raw = json.loads(content or "")
    except Exception:
        logger.exception("Last session mood model call failed")
        return None
    if not isinstance(raw, dict):
        logger.warning("Last session mood response was not an object")
        return None
    return normalise(raw)


def _stored_mood(session):
    from aiflow.models import UserSession

    stored = (
        UserSession.objects.filter(pk=session.pk)
        .values_list("last_session_mood", flat=True)
        .first()
    )
    if isinstance(stored, dict):
        return stored
    return {}


def save(session, messages, model=None):
    """Write last_session_mood. None leaves the row unchanged.

    A stored end_mood_context skips the model call so close and idle
    do not both call the model.
    """
    from aiflow.models import UserSession

    stored = _stored_mood(session)
    if str(stored.get("end_mood_context") or "").strip():
        logger.info(
            "Last session mood already stored (session_key=%s)",
            session.session_key,
        )
        return None

    result = analyze(messages, model=model)
    if result is None:
        return None

    updated = UserSession.objects.filter(pk=session.pk).update(last_session_mood=result)
    if not updated:
        logger.warning(
            "Last session mood was not saved (session_key=%s)",
            session.session_key,
        )
        return None
    session.last_session_mood = result
    logger.info("Last session mood saved (session_key=%s)", session.session_key)
    return result
