import logging
from agents import function_tool, RunContextWrapper

from aiflow.core.database import get_latest_analysis

logger = logging.getLogger(__name__)
from dataclasses import dataclass

@dataclass
class UserContext:
    user_id: int
    session_id: str

@function_tool
async def fetch_latest_analysis(
    ctx: RunContextWrapper[UserContext],
    analysis_name: str,) -> dict:
    """
    Fetch the latest analysis response for a user by analysis name.
    """
    logger.info("--- fetch_latest_analysis ----")
    try:
        analysis_response = get_latest_analysis(user_id=int(ctx.context.user_id),analysis_name=analysis_name,)
        if not analysis_response:
            logger.warning(f"No analysis found for user_id={ctx.context.user_id}, analysis_name={analysis_name}")
            return {"success": False,"data": "no data",}

        return {"success": True,"data": analysis_response,}

    except ValueError as e:
        logger.error(f"Invalid user_id={ctx.context.user_id}: {e}")
        return {"success": False,"data": "no data"}

    except Exception as e:
        logger.warning(f"Error fetching latest analysis for user_id={ctx.context.user_id}, analysis_name={analysis_name}")
        return {"success": False,"data": "no data",}