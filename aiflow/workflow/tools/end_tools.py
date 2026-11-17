import logging
from agents import function_tool, RunContextWrapper
from aiflow.core.database import end_user_session
from channels.db import database_sync_to_async

logger = logging.getLogger(__name__)

from dataclasses import dataclass

@dataclass
class UserContext:
    user_id: int
    session_id: str
@function_tool
async def end_session(
    ctx: RunContextWrapper[UserContext],
) -> dict:
    """End the current conversation session. This tool call is what actually ends
    the session — speaking a goodbye alone does NOT end it.

    You MUST call this every time you give a real closing farewell: once the
    farewell has been fully spoken in this same turn, calling this tool is
    required, not optional. Do not rely on the spoken goodbye by itself.

    Ordering: speak the complete farewell FIRST, then call this as the very last
    action of the turn. Never call it instead of speaking, never call it before
    the farewell is finished, and never announce or mention this tool to the
    user (call it silently in the background)."""
    try:
        session_key = ctx.context.session_id

        logger.info(f"--- end_session TOOL invoked --- {session_key}")

        response = await database_sync_to_async(end_user_session)(
            session_key
        )

        return {
            "action": "end_session",
            "message": response,
        }

    except Exception:
        logger.exception("[end_session ERROR]")
        return {
            "action": "end_session",
            "message": "failed",
        }