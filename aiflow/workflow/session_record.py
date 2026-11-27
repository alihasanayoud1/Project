"""Session record.

Stored on the closed session under the sheet technical labels:
agency_gained, cognitive_readiness, self_awareness, and each source quote,
plus a confidence from 0 to 1 for each label.
The stored record is not read back into a later session.
"""

import json
import logging
import os

from aiflow.workflow.prompts.base.session_record_prompt import BASE_PROMPT

logger = logging.getLogger(__name__)

INSUFFICIENT = "Insufficient information"
NOT_APPLICABLE = "Not applicable to current conversation"
CONFIDENCE_MIN = 0.6

AGENCY_GAINED_LABELS = (
    "Decreased agency",
    "Unchanged",
    "More capable",
    INSUFFICIENT,
    NOT_APPLICABLE,
)
COGNITIVE_READINESS_LABELS = (
    "Overloaded or unfocused",
    "Partially organised",
    "Ready to focus, plan, or begin a task",
    INSUFFICIENT,
    NOT_APPLICABLE,
)
SELF_AWARENESS_LABELS = (
    "No new insight",
    "Some recognition",
    "Clear understanding of patterns or impact",
    INSUFFICIENT,
)

JUDGMENTS = (
    ("agency_gained", AGENCY_GAINED_LABELS),
    ("cognitive_readiness", COGNITIVE_READINESS_LABELS),
    ("self_awareness", SELF_AWARENESS_LABELS),
)


def _response_format():
    properties = {}
    required = []
    for name, labels in JUDGMENTS:
        properties[name] = {"type": "string", "enum": list(labels)}
        properties[f"{name}_confidence"] = {"type": "number"}
        properties[f"{name}_source_quote"] = {"type": "string"}
        required.extend([name, f"{name}_confidence", f"{name}_source_quote"])
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "session_record",
            "strict": False,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": properties,
                "required": required,
            },
        },
    }


RESPONSE_FORMAT = _response_format()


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
    if label not in allowed or confidence < CONFIDENCE_MIN:
        return INSUFFICIENT
    return label


def normalise(raw):
    """Apply the label and confidence rules to one model payload."""
    result = {}
    for name, labels in JUDGMENTS:
        confidence = _confidence(raw.get(f"{name}_confidence"))
        result[name] = _label(raw.get(name), confidence, labels)
        result[f"{name}_confidence"] = confidence
        result[f"{name}_source_quote"] = _quote(raw.get(f"{name}_source_quote"))
    return result


def _transcript(messages):
    """Drop the synthetic opening turn, same as session close."""
    parts = []
    for msg in list(messages or [])[1:]:
        if not isinstance(msg, dict):
            continue
        user_text = msg.get("user_text") or ""
        reply_text = msg.get("assistant_text") or ""
        if not isinstance(user_text, str):
            user_text = str(user_text)
        if not isinstance(reply_text, str):
            reply_text = str(reply_text)
        parts.append(f"User: {user_text}\nKAION: {reply_text}")
    return "\n\n".join(parts)


def analyze(messages, model=None):
    """One direct call on the closed-session transcript.

    Returns the normalised record, or None when the call fails.
    `model` overrides the MODEL environment value for this call.
    """
    transcript = _transcript(messages)
    if not transcript.strip():
        logger.info("No transcript for session record")
        return None

    model_name = os.getenv("MODEL") if model is None else model

    try:
        response = _client().chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": BASE_PROMPT},
                {"role": "user", "content": "TRANSCRIPT:\n" + transcript},
            ],
            response_format=RESPONSE_FORMAT,
        )
        content = response.choices[0].message.content
        raw = json.loads(content or "")
    except Exception:
        logger.exception("Session record model call failed")
        return None
    if not isinstance(raw, dict):
        logger.warning("Session record response was not an object")
        return None
    return normalise(raw)


def _stored_record(session):
    from aiflow.models import UserSession

    stored = (
        UserSession.objects.filter(pk=session.pk)
        .values_list("session_record", flat=True)
        .first()
    )
    if isinstance(stored, dict):
        return stored
    return {}


def _all_labels_stored(stored):
    return all(str(stored.get(name) or "").strip() for name, _labels in JUDGMENTS)


def save(session, messages, model=None):
    """Write session_record. None leaves the row unchanged.

    Stored labels for all three judgments skip the model call so close and
    idle do not both call the model.
    """
    from aiflow.models import UserSession

    stored = _stored_record(session)
    if _all_labels_stored(stored):
        logger.info(
            "Session record already stored (session_key=%s)",
            session.session_key,
        )
        return None

    result = analyze(messages, model=model)
    if result is None:
        return None

    updated = UserSession.objects.filter(pk=session.pk).update(session_record=result)
    if not updated:
        logger.warning(
            "Session record was not saved (session_key=%s)",
            session.session_key,
        )
        return None
    session.session_record = result
    logger.info("Session record saved (session_key=%s)", session.session_key)
    return result
