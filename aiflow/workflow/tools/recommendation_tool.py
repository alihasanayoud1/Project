from agents import function_tool
from aiflow.core.managers.recommendation import fetch_next_recommendation
import logging
logger = logging.getLogger(__name__)
from dataclasses import dataclass

from agents import function_tool, RunContextWrapper

@dataclass
class UserContext:
    user_id: int
    
def build_response(recommendation: dict, must_do: str, next_step_override: str = None):
    return {
        "nextStep": next_step_override or recommendation.get("nextStep"),
        "must_do": must_do,
        "instructions": recommendation.get("conversationGuidance", {}).get("instructions", []),
    }

def map_next_step_to_action(next_step: str):
    mapping = {
        "NORMAL_CONVERSATION": ("continue normal conversation about brain health", None),
        "ASK_TEST_QUESTION": ("continue the get-to-know flow", "Start Topic (get to know you)"),
        "RECOMMEND_GAME": ("offer a game", None),
    }
    return mapping.get(next_step, ("continue normal conversation", None))

@function_tool
async def fetch_recommendation(    
        ctx: RunContextWrapper[UserContext],
        user_signal: str = "neutral") -> dict:
    try:
        logger.info("--- fetch_recommendation ---")
        recommendation = await fetch_next_recommendation(ctx.context.session_id, ctx.context.user_id, extended =0 , next_step_hint="auto", user_signal= user_signal)
        next_step = recommendation.get("nextStep")
        must_do, next_step_override = map_next_step_to_action(next_step)

        return build_response(recommendation, must_do, next_step_override)

    except Exception as e:
        logger.info(f"[fetch_recommendation ERROR]: {e}")
        return 