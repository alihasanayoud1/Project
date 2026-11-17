# aiflow/agent_streaming/tools/conclusion_tools.py
from agents import  function_tool
from aiflow.core.database import get_user_conclusion
import logging
logger = logging.getLogger(__name__)

@function_tool
async def fetch_user_conclusion(user_id: str) -> str:
    logger.info("--- fetch_user_conclusion ----")
    conclusion = get_user_conclusion(user_id)

    return conclusion

