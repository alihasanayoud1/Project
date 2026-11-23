from agents import function_tool, RunContextWrapper
from dataclasses import dataclass
from aiflow.utils.semantic_search import search_all_history, search_documents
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

@function_tool
async def search_knowledge_base(query: str) -> dict:
    """Search the knowledge base when the user's message relates to any of the covered topics,
    including motivation, attention, memory, learning, emotions, addiction, communication, 
    neuroscience, sleep, nutrition, and wellbeing.
    """
    try:
        logger.info("--- search_knowledge_base TOOL --- query=%s", query)
        result = await search_documents(query)
        return {
            "query": query,
            "result": result,
        }

    except Exception as e:
        logger.exception("[search_knowledge_base ERROR]")
        return {
            "error": str(e),
            "result": None,
        }
