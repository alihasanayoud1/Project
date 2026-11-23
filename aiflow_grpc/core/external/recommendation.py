# aiflow/services/recommendation_api.py
import httpx
import logging
from aiflow.core.database import create_log
from asgiref.sync import sync_to_async

logger = logging.getLogger(__name__)
create_log_async = sync_to_async(create_log, thread_sensitive=True)

RECOMMENDATION_URL = "https://kaion-profiling-dev-e2aveed3deaubbhf.southeastasia-01.azurewebsites.net/recommendations/next?extend=0"
# The profiling service root, shared with cfs_context.py and profiling.py.
PROFILING_BASE_URL = RECOMMENDATION_URL[:RECOMMENDATION_URL.find("/recommendations")]

async def recommendation_api(
    session_key: str,
    user_id: str,
    extended: bool = False,
    next_step_hint: str = "auto",
    user_signal: str = "neutral",
    timeout: float = 6.0
) -> dict:
    headers = {
        "accept": "application/json",
        "x-session-id": session_key,
        "x-user-id": str(user_id),
    }

    params = {
        "extended": int(extended),
        "nextStep": next_step_hint,
        "userSignal": user_signal
    }

    payload = {"headers": headers, "params": params}

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(RECOMMENDATION_URL, headers=headers, params=params)
        response.raise_for_status()
        data = response.json()

        await create_log_async(
            session_key=session_key,
            input_data=payload,
            output_data=data,
            name="Recommendation API"
        )

        return data

    except httpx.HTTPStatusError as e:
        await create_log_async(
            session_key=session_key,
            input_data=payload,
            output_data=str(e),
            name="Recommendation API - HTTP error"
        )
        return {"status": "error", "flow_status": "error", "message": str(e)}

    except Exception as e:
        logger.warning(f"recommendation_api Error: {str(e)}")
        await create_log_async(
            session_key=session_key,
            input_data=payload,
            output_data=str(e),
            name="Recommendation API - Exception"
        )
        return {"status": "error", "flow_status": "error", "message": str(e)}