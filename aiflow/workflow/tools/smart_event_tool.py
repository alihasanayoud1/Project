import logging

from channels.db import database_sync_to_async

from agents import function_tool, RunContextWrapper
from dataclasses import dataclass

from aiflow.core.managers.smart_event import EventService


logger = logging.getLogger(__name__)


@dataclass
class UserContext:
    user_id: str
    session_id: str


@function_tool
async def emit_smart_event(
    ctx: RunContextWrapper[UserContext],
    event_type: str,
    payload: str,
    execute_at: str = None,
    priority: int = 5,
    outcome: str = None,
    recurrence_key: str = None,
) -> dict:
    try:
        user_id = ctx.context.user_id
        session_id = ctx.context.session_id

        spoken = payload.strip() if isinstance(payload, str) else ""
        if not spoken:
            return {
                "success": False,
                "skipped": True,
                "reason": "empty_payload",
            }
        payload_dict = {"raw": spoken[:240]}

        logger.info(f"[emit_smart_event payload]: {payload_dict}")

        event = await database_sync_to_async(EventService.emit)(
            user=user_id,
            session=session_id,
            event_type=event_type,
            payload=payload_dict,
            execute_at=execute_at,
            outcome=outcome,
            recurrence_key=recurrence_key,
        )

        if event is None:
            logger.info("[emit_smart_event skipped]: no valid future execute_at")
            return {
                "success": False,
                "skipped": True,
                "reason": "no_valid_future_time",
            }

        return {
            "success": True,
            "event": {
                "id": str(event.id),
                "type": event_type,
                "status": "pending",
            },
            "context": {
                "session_id": session_id,
                "user_id": user_id,
            },
        }

    except Exception as e:
        logger.exception("[emit_smart_event ERROR]")
        return {
            "success": False,
            "error": str(e),
        }


@function_tool
async def update_smart_event_status(
    ctx: RunContextWrapper[UserContext],
    event_id: str,
    status: str = None,
    user_response: str = None,
    execute_at: str = None,
    payload: str = None,
    outcome: str = None,
    recurrence_key: str = None,
    remind_at: str = None,
    reminders: str = None,
) -> dict:
    try:
        event = await database_sync_to_async(
            EventService.update_status
        )(
            event_id,
            status,
            user_response,
            execute_at,
            payload,
            outcome=outcome,
            recurrence_key=recurrence_key,
            remind_at=remind_at,
            reminders=reminders,
            user=ctx.context.user_id,
        )

        if not event:
            return {
                "success": False,
                "error": "Event not found",
            }

        logger.info(f"[update_smart_event_status]: {event.id} - {event.status}")

        return {
            "success": True,
            "event_id": str(event.id),
            "status": event.status,
        }

    except Exception as e:
        logger.exception("[update_smart_event_status ERROR]")
        return {
            "success": False,
            "error": str(e),
        }


@function_tool
async def recall_related_events(
    ctx: RunContextWrapper[UserContext],
    recurrence_key: str,
) -> dict:
    """Return past events whose recurrence key exactly matches the supplied key."""
    try:
        matches = await database_sync_to_async(EventService.recall_related)(
            ctx.context.user_id,
            recurrence_key,
        )
        outcomes = [row["outcome"] for row in matches if row.get("outcome")]
        logger.info(
            "[recall_related_events] recurrence_key=%s matches=%s",
            recurrence_key,
            len(matches),
        )
        return {
            "recurrence_key": recurrence_key,
            "matches": matches,
            "outcomes": outcomes,
        }
    except Exception as e:
        logger.exception("[recall_related_events ERROR]")
        return {
            "recurrence_key": recurrence_key,
            "matches": [],
            "outcomes": [],
            "error": str(e),
        }