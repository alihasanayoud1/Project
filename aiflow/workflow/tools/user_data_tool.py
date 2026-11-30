import logging
import os

from agents import RunContextWrapper, function_tool
from channels.db import database_sync_to_async

from aiflow.core.database.user_data import (
    add_user_data_item,
    list_user_data_for_agent,
    record_feedback,
    update_user_data_item,
)
from aiflow.core.database.user_model import (
    IN_SESSION_PATTERN_TYPES,
    add_in_session_pattern,
    add_stated_model_item,
)
from aiflow.models import UserDataFeedbackType, UserDataType
from aiflow.workflow import entity_schema

logger = logging.getLogger(__name__)

MAX_FEEDBACK_LENGTH = 2000
# Saved in the turn the user says them, through the user model's own writers.
STATED_MODEL_TYPES = {UserDataType.GOAL_STATE, UserDataType.OPEN_LOOP, "progress"}
ENABLE_SMARTEVENT = os.getenv("ENABLE_SMARTEVENT", "false").lower() == "true"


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


async def add_user_data(
    ctx: RunContextWrapper,
    data_type: str,
    value: str,
    key: str = "",
    execute_at: str = "",
    event_type: str = "EVENT",
    recurrence_key: str = "",
    time_given: bool = True,
    point_a: str = "",
    point_b: str = "",
    barrier: str = "",
    kind: str = "",
    item_id: int = 0,
    quote: str = "",
    domain: str = "",
) -> dict:
    """Add one new item the user stated to their user model. Silent: never
    mention it to the user.

    data_type "entity_memory": a fact the user clearly stated about
    themselves or their own family in this conversation (never a guess,
    never a credential; health, gender and addictions only when stated
    plainly). key is "category.field", one of the KEYS listed below, or
    goals.goal|current_goal|focus|what_to_achieve; speaking.tone (warm|
    direct)|pace (slower|faster)|verbosity (brief|detailed)|name_usage
    (never|use_preferred)|avoid_topics (comma-separated taxonomy topic ids).
    value is the fact in a few words (identity.birth_year: a year, not an
    age). A key that already holds a value is replaced (the old value is
    kept).

    data_type "smart_event": a concrete future plan, task or appointment,
    even when the user only mentions it as the topic ("about the job
    interview tomorrow"). value is a short action ("job interview",
    "gym at 7"), execute_at its ISO 8601 time resolved from CURRENT
    DATETIME / TIMEZONE (must be in the future).
    Day and hour known → call it in that same turn with the full time.
    Only a day, no hour ("tomorrow", "on Friday") → first ask the user once
    what time, then call it with the hour they give. If they give no hour
    (do not know, skip the question, move on without dropping the plan) →
    call it with execute_at = the date only (YYYY-MM-DD) and
    time_given=false: it is set to 09:00 that day.
    event_type "EVENT" for appointments, "TASK" for actions/commitments, or
    "REMINDER" when the user explicitly asks to be reminded to do an action.
    A plan already in USER UPCOMING EVENTS is NOT new: update it instead.
    duplicate=true in the result means it was already saved; do not add it again.

    data_type "goal_state": a goal the user clearly states as their own
    ("I want to become a team lead"). value is the goal in a few words; add
    point_a (where they are now), point_b (where they want to be) and barrier
    (what THEY say is in the way) only when they said it. Call it again with
    the same goal to add a part they state later. Never save your own guess.

    data_type "open_loop": something the user leaves open for a later
    follow-up, with no date: kind "commitment" (they will try or do
    something), "experiment" (they are testing a change) or "unresolved" (a
    problem or decision still open). A plan with a day or time is a
    smart_event instead.

    data_type "progress": the user reports progress or a setback on a goal in
    the user model. value is a short note; item_id is that goal's item_id. Add
    kind "achieved" when they say they reached the goal, "abandoned" when they
    dropped it, "active" when they take a dropped goal up again.

    data_type "observation" | "hypothesis": a pattern you notice in THIS
    conversation, only when the user described it themselves or it came up
    more than once (observation), or a tentative explanation that fits what
    they said (hypothesis). value is the pattern in one short sentence; quote
    is the user's own words that show it, exactly as they said them
    (required); domain one of cognition|emotion|behavior|relationships|
    movement|sleep|habits|work|strength|other. It stays unconfirmed until the
    user agrees (record_user_data_feedback). At most 5 per conversation; never
    one per turn, never a guess with nothing the user said behind it.

    To change or remove an item that already exists use update_user_data.

    KEYS (category.field|field|…):
    {KEYS}
    """
    data_type = data_type.strip().lower()
    if data_type == UserDataType.SMART_EVENT and not ENABLE_SMARTEVENT:
        logger.warning("add_user_data smart_event rejected: ENABLE_SMARTEVENT is off (session=%s)",
                       ctx.context.session_id)
        return {"success": False, "reason": "smart_events_disabled"}

    user_id = int(ctx.context.user_id)
    if data_type in IN_SESSION_PATTERN_TYPES:
        try:
            result = await database_sync_to_async(add_in_session_pattern)(
                user_id, data_type, value=value, quote=quote, domain=domain,
                session=ctx.context.session_id,
            )
        except Exception:
            logger.exception("Failed to add a pattern (user_id=%s, data_type=%s)", user_id, data_type)
            return {"success": False, "reason": "storage_error"}
        logger.info(
            "add_user_data (user_id=%s session=%s data_type=%s) -> success=%s reason=%s",
            user_id, ctx.context.session_id, data_type, result.get("success"), result.get("reason", "-"),
        )
        return result

    if data_type in STATED_MODEL_TYPES:
        try:
            result = await database_sync_to_async(add_stated_model_item)(
                user_id, data_type, value=value, point_a=point_a, point_b=point_b,
                barrier=barrier, kind=kind, item_id=item_id or None,
                session=ctx.context.session_id,
            )
        except Exception:
            logger.exception("Failed to add user model item (user_id=%s, data_type=%s)", user_id, data_type)
            return {"success": False, "reason": "storage_error"}
        logger.info(
            "add_user_data (user_id=%s session=%s data_type=%s kind=%s item_id=%s) -> success=%s reason=%s",
            user_id, ctx.context.session_id, data_type, kind or "-", item_id or "-",
            result.get("success"), result.get("reason", "-"),
        )
        return result

    try:
        result = await database_sync_to_async(add_user_data_item)(
            user_id,
            data_type,
            key=key,
            value=value,
            session=ctx.context.session_id,
            event_type=event_type,
            execute_at=execute_at.strip(),
            recurrence_key=recurrence_key.strip(),
            time_given=bool(time_given),
        )
    except Exception:
        logger.exception("Failed to add user data (user_id=%s, data_type=%s)", user_id, data_type)
        return {"success": False, "reason": "storage_error"}
    # The value is not logged: it can be a personal fact about the user.
    logger.info(
        "add_user_data (user_id=%s session=%s data_type=%s key=%s execute_at=%s time_given=%s)"
        " -> success=%s reason=%s duplicate=%s",
        user_id, ctx.context.session_id, data_type, key or "-", execute_at or "-", time_given,
        result.get("success"), result.get("reason", "-"), result.get("duplicate", False),
    )
    return result


# The entity keys come from entity_schema, the same list the validation in
# add_user_data_item uses, so the model is never told a key that is refused.
add_user_data.__doc__ = add_user_data.__doc__.replace(
    "{KEYS}", entity_schema.key_list("\n    ")
)
add_user_data = function_tool(add_user_data)


@function_tool
async def update_user_data(
    ctx: RunContextWrapper,
    item_id: str,
    new_value: str = "",
    reason: str = "",
    remove: bool = False,
    status: str = "",
    execute_at: str = "",
    remind_at: str = "",
    reminders: str = "",
    outcome: str = "",
) -> dict:
    """Change an item that already exists in the user model. It is updated
    in place; never add a second copy with add_user_data instead.

    item_id: the item_id from get_user_data, or for a smart event the "id"
    shown in USER UPCOMING EVENTS. Put the user's own words in reason.
    Previous values are kept.

    Entity fact (only when the user explicitly corrects it or asks you to
    forget it): the corrected value in new_value, or remove=true.

    Smart event — set only what changed:
    - the plan moves to another time → execute_at (new ISO 8601 time)
    - remind them at some point, plan stays → remind_at (ISO 8601);
      never change execute_at for this
    - stop reminding, plan still stands → reminders="off" ("on" undoes it)
    - it happened → status="completed", with outcome
    - the plan is dropped → status="cancelled" (or remove=true)
    - outcome: one short clause of what followed, without pronouns
      ("stuck this time")
    - new_value: a new short description of the plan
    """
    if not ENABLE_SMARTEVENT and any((status, execute_at, remind_at, reminders, outcome)):
        return {"success": False, "reason": "smart_events_disabled"}

    user_id = int(ctx.context.user_id)
    try:
        return await database_sync_to_async(update_user_data_item)(
            user_id,
            item_id,
            new_value=new_value,
            remove=remove,
            reason=reason.strip()[:MAX_FEEDBACK_LENGTH],
            session=ctx.context.session_id,
            status=status,
            execute_at=execute_at,
            remind_at=remind_at,
            reminders=reminders,
            outcome=outcome,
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
