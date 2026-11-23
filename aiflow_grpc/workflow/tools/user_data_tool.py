import logging

from agents import RunContextWrapper, function_tool
from channels.db import database_sync_to_async

from aiflow.core.database.user_data import (
    apply_user_edit,
    list_user_data_for_agent,
    record_feedback,
)
from aiflow.models import UserDataFeedbackType, UserDataType

logger = logging.getLogger(__name__)

MAX_FEEDBACK_LENGTH = 2000


@function_tool
async def get_user_data(ctx: RunContextWrapper, data_type: str = "all") -> dict:
    """List what is stored about the user, so you can answer "what do you know
    about me?" or find the item_id before an edit or feedback.

    data_type: "all", "entity_memory" (facts the user told you),
    "kpi_result" (neuroplasticity KPIs), "goal_challenge" (goals and
    challenges inferred from conversations), "smart_event" (plans and
    reminders), "goal_state" (goals with Point A → Point B and barriers),
    "observation" (observed patterns), "hypothesis" (working hypotheses) or
    "open_loop" (commitments, experiments, awaited outcomes). Each item has a
    status: confirmed, supported, hypothesis, rejected or unknown. Only
    "editable" items can be changed with update_user_data.
    """
    data_type = data_type.strip().lower()
    if data_type != "all" and data_type not in UserDataType.values:
        return {"success": False, "reason": "invalid_data_type"}

    user_id = int(ctx.context.user_id)
    try:
        items = await database_sync_to_async(list_user_data_for_agent)(
            user_id, None if data_type == "all" else data_type
        )
    except Exception:
        logger.exception("Failed to load user data (user_id=%s)", user_id)
        return {"success": False, "reason": "storage_error"}
    return {"success": True, "items": items}


@function_tool
async def update_user_data(
    ctx: RunContextWrapper,
    item_id: int,
    new_value: str = "",
    reason: str = "",
    remove: bool = False,
) -> dict:
    """Correct or remove a stored fact about the user.

    Call only when the user explicitly corrects a fact or asks you to forget
    it, and only for an item get_user_data marks as editable. Pass the
    corrected value in new_value, or remove=true to delete it. Put the
    user's own words for the change in reason. Previous values are kept.
    """
    user_id = int(ctx.context.user_id)
    try:
        return await database_sync_to_async(apply_user_edit)(
            user_id,
            item_id,
            new_value,
            remove=remove,
            reason=reason.strip()[:MAX_FEEDBACK_LENGTH],
            session=ctx.context.session_id,
        )
    except Exception:
        logger.exception("Failed to update user data (user_id=%s, item_id=%s)", user_id, item_id)
        return {"success": False, "reason": "storage_error"}


@function_tool
async def record_user_data_feedback(
    ctx: RunContextWrapper,
    item_id: int,
    feedback_type: str,
    comment: str,
    aspect: str = "",
    suggested_value: str = "",
) -> dict:
    """Save the user's feedback on one stored item (any type).

    feedback_type: "agree", "partially_agree", "disagree", "unsure",
    "correction" (the user says it is wrong and gives the right version) or
    "remove" (the user wants it gone). comment: the user's feedback in their
    own words. aspect: optional part of the item, e.g. a KPI dimension or a
    goal title. Use this for items that are not editable; for an editable
    fact the user corrects, call update_user_data instead.

    The feedback also moves the item's status: agree → confirmed,
    partially_agree → supported, unsure → hypothesis, disagree / correction /
    remove → rejected (KPIs keep their status). Use it when the user
    confirms or rejects a pattern, hypothesis or goal you put to them.
    """
    feedback_type = feedback_type.strip().lower()
    comment = comment.strip()
    if feedback_type not in UserDataFeedbackType.values:
        return {"success": False, "reason": "invalid_feedback_type"}
    if not comment:
        return {"success": False, "reason": "comment_required"}

    user_id = int(ctx.context.user_id)
    try:
        return await database_sync_to_async(record_feedback)(
            user_id,
            item_id,
            feedback_type,
            comment=comment[:MAX_FEEDBACK_LENGTH],
            aspect=aspect.strip(),
            suggested_value=suggested_value.strip()[:MAX_FEEDBACK_LENGTH] or None,
            session=ctx.context.session_id,
        )
    except Exception:
        logger.exception("Failed to save user data feedback (user_id=%s, item_id=%s)", user_id, item_id)
        return {"success": False, "reason": "storage_error"}
