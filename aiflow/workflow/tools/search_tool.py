from agents import function_tool, RunContextWrapper
from dataclasses import dataclass
from aiflow.utils.semantic_search import search_all_history
import logging

logger = logging.getLogger(__name__)


@dataclass
class UserContext:
    user_id: str

@function_tool
async def search_conversation_memory(
    ctx: RunContextWrapper[UserContext],
    query: str,
    scope: str = "all"
) -> dict:
    try:
        user_id = ctx.context.user_id
        session_id = getattr(ctx.context, "session_id", None)

        logger.info("--- semantic_search TOOL ---")
        logger.info(f"user_id = {user_id}")
        logger.info(f"query = {query}")
        logger.info("scope=%s", scope)


        result = await search_all_history(user_id, query, exclude_session_key=session_id, scope=scope)

        return {
            "user_id": user_id,
            "query": query,
            "result": result,
        }

    except Exception as e:
        logger.exception("[semantic_search ERROR]")
        return {
            "error": str(e),
            "result": None,
        }