import logging
from aiflow.core.external import recommendation_api 

logger = logging.getLogger(__name__)

async def fetch_next_recommendation(
    session_key: str,
    user_id: str,
    extended: bool = False,
    next_step_hint: str = "auto",
    user_signal: str = "neutral"
) -> dict:
    
    try:
        data = await recommendation_api(
            session_key=session_key,
            user_id=user_id,
            extended=extended,
            next_step_hint=next_step_hint,
            user_signal=user_signal
        )

        if data is None:
            return _get_fallback_recommendation()

        return data

    except Exception as e:
        logger.error(f"[fetch_next_recommendation ERROR]: {e}")
        return _get_fallback_recommendation()

def _get_fallback_recommendation() -> dict:
    return {
        "nextStep": "NORMAL_CONVERSATION",
        "tone": "NEUTRAL",
        "mode": "DEFAULT",
        "test": {
            "shouldAsk": False,
            "suggestedType": None,
            "question": None
        },
        "game": {
            "shouldRecommend": False,
            "recommendation": None
        },
        "conversationGuidance": {
            "reasons": ["Service unavailable - using default fallback"],
            "instructions": ["Continue with standard conversation flow"]
        }
    }

