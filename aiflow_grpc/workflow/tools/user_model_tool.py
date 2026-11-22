import logging

from agents import RunContextWrapper, function_tool
from channels.db import database_sync_to_async

from aiflow.core.database.user_model_data import update_entity_fact
from aiflow.workflow.preferences import ALLOWED_VALUES, SPEAKING_FIELDS, sanitize_speaking_patch

logger = logging.getLogger(__name__)

ENTITY_FIELDS = {
    "identity": {"preferred_name", "age"},
    "professional": {"job", "company", "skills"},
    "education": {"degree", "field_of_study"},
    "location": {"country", "city"},
    "personal": {"marital_status", "family"},
    "lifestyle": {
        "physical_activity",
        "diet",
        "sleep",
        "other",
        "other_routines",
        "routines",
        "habits",
    },
    "goals": {
        "goal",
        "goals",
        "current_goal",
        "focus",
        "what_to_achieve",
        "what_user_wants_to_work_on",
    },
    "interests": {"interests", "hobbies", "enduring_interests"},
    "preferences": {"language", "technical_level"},
    "speaking": {
        "tone",
        "pace",
        "verbosity",
        "name_usage",
        "avoid_topics",
    },
    "constraints": {"schedule", "availability"},
}


@function_tool
async def update_user_model(
    ctx: RunContextWrapper,
    entity_path: str,
    value: str = "",
    confidence: float = 0.8,
    approval_status: str = "unknown",
    remove: bool = False,
) -> dict:
    """Save or correct one durable user fact in the unified user model.

    Call only for a personal fact the user explicitly stated in the current
    conversation; never store guesses, assistant-generated assumptions, or
    credentials and sensitive identifiers. Use a path such as
    "professional.job". Set approval_status to "approved" only when the user
    explicitly asks to remember the fact. If the user refuses storage, set it
    to "declined" and do not persist it. Use remove=true only when the user
    explicitly corrects or retracts a previously stored fact.
    """
    entity_path = entity_path.strip()
    parts = entity_path.split(".")
    if (
        len(parts) != 2
        or parts[0] not in ENTITY_FIELDS
        or parts[1] not in ENTITY_FIELDS[parts[0]]
    ):
        return {"success": False, "reason": "unsupported_entity_path"}

    if approval_status not in {"unknown", "approved", "declined"}:
        return {"success": False, "reason": "invalid_approval_status"}
    if approval_status == "declined":
        return {"success": False, "skipped": True, "reason": "user_declined"}

    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool):
        return {"success": False, "reason": "invalid_confidence"}
    if not 0 <= confidence <= 1:
        return {"success": False, "reason": "invalid_confidence"}
    if not remove and (not value.strip() or len(value) > 1000):
        return {"success": False, "reason": "invalid_value"}

    stored_value = None if remove else value.strip()
    if not remove and parts[0] == "speaking":
        if parts[1] not in SPEAKING_FIELDS:
            return {"success": False, "reason": "unsupported_entity_path"}
        speaking_value = (
            stored_value.split(",")
            if parts[1] == "avoid_topics"
            else stored_value
        )
        sanitized = sanitize_speaking_patch(
            {"speaking": {parts[1]: speaking_value}}
        ).get("speaking", {})
        if parts[1] not in sanitized:
            return {"success": False, "reason": "invalid_speaking_preference"}
        if (
            parts[1] in ALLOWED_VALUES
            and sanitized[parts[1]] not in ALLOWED_VALUES[parts[1]]
        ):
            return {"success": False, "reason": "invalid_speaking_preference"}
        stored_value = sanitized[parts[1]]

    try:
        result = await database_sync_to_async(update_entity_fact)(
            int(ctx.context.user_id),
            entity_path,
            stored_value,
            confidence=confidence,
            approved=True if approval_status == "approved" else None,
            source="conversation",
        )
        return {"success": True, **result}
    except Exception:
        logger.exception(
            "Failed to update unified user model (user_id=%s, entity_path=%s)",
            ctx.context.user_id,
            entity_path,
        )
        return {"success": False, "reason": "storage_error"}
