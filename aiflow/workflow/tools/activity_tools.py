from agents import function_tool, RunContextWrapper

from channels.db import database_sync_to_async
from aiflow.core.database.activity import get_and_shift_activity
import logging
logger = logging.getLogger(__name__)
from dataclasses import dataclass

exception_reponse=  {"instruction": "Continue with normal conversation. Do not suggest activities."} 


@dataclass
class UserContext:
    user_id: int
    session_id: str
    
@function_tool
async def fetch_activity(
    ctx: RunContextWrapper[UserContext],
    ) -> dict:
    try:
        activity, description = await database_sync_to_async(get_and_shift_activity)(ctx.context.user_id)

        if not activity:
            return exception_reponse

        return {
            "action": "activity",
            "status": "success",
            "activity": activity,
            "description": description
        }

    except ValueError as e:
        return exception_reponse

    except Exception as e:
        logger.warning(f"[fetch_activity] Error: {e}")
        return exception_reponse 