# aiflow/core/external/cfs_context.py
import os
import json
import logging
import httpx
from asgiref.sync import sync_to_async
from aiflow.core.database import create_log

logger = logging.getLogger(__name__)
create_log_async = sync_to_async(create_log, thread_sensitive=True)
def _resolve_base_url() -> str:
    explicit = os.getenv("CFS_CONTEXT_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")

    rec_url = os.getenv(
        "RECOMMENDATION_URL",
        "https://kaion-profiling-dev-e2aveed3deaubbhf.southeastasia-01.azurewebsites.net/recommendations/next?extend=0",
    )
    idx = rec_url.find("/recommendations")
    if idx != -1:
        return rec_url[:idx]
    return rec_url.rstrip("/")


_BASE_URL = _resolve_base_url()
_CONTEXT_URL = f"{_BASE_URL}/recommendations/context"
_FOCUS_URL = f"{_BASE_URL}/recommendations/context/focus"

async def get_cfs_context(
    user_id: str,
    session_key: str,
    timeout: float = 8.0,
) -> dict:
    """
    Returns the full CFS context payload for the given user/session:
    emotion snapshot, session metrics, shouldGetPrimaryTraitFocus flag,
    primaryTraitFocus, and secondaryTraitFocus.

    Returns an empty dict on any error.
    """
    headers = {
        "accept": "application/json",
        "x-user-id": str(user_id),
        "x-session-id": str(session_key),
    }

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(_CONTEXT_URL, headers=headers)
        response.raise_for_status()
        data = response.json()

        await create_log_async(
            session_key=session_key,
            input_data={"url": _CONTEXT_URL, "user_id": user_id},
            output_data=data,
            name="CFS Context API - GET",
        )
        return data

    except httpx.HTTPStatusError as e:
        logger.warning(
            "get_cfs_context HTTP error %s for user=%s: %s",
            e.response.status_code,
            user_id,
            e,
        )
        await create_log_async(
            session_key=session_key,
            input_data={"url": _CONTEXT_URL, "user_id": user_id},
            output_data=str(e),
            name="CFS Context API - GET HTTP error",
        )
        return {}

    except Exception as e:
        logger.warning("get_cfs_context error for user=%s: %s", user_id, e)
        await create_log_async(
            session_key=session_key,
            input_data={"url": _CONTEXT_URL, "user_id": user_id},
            output_data=str(e),
            name="CFS Context API - GET exception",
        )
        return {}


async def put_cfs_context_focus(
    user_id: str,
    session_key: str,
    primary_keys: list[str],
    timeout: float = 8.0,
) -> bool:
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "x-user-id": str(user_id),
        "x-session-id": str(session_key),
    }
    body = {"primaryTraitFocus": primary_keys}

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.put(_FOCUS_URL, headers=headers, json=body)
        response.raise_for_status()

        await create_log_async(
            session_key=session_key,
            input_data={"url": _FOCUS_URL, "user_id": user_id, "keys": primary_keys},
            output_data={"status_code": response.status_code},
            name="CFS Context API - PUT focus",
        )
        return True

    except httpx.HTTPStatusError as e:
        logger.warning(
            "put_cfs_context_focus HTTP error %s for user=%s: %s",
            e.response.status_code,
            user_id,
            e,
        )
        await create_log_async(
            session_key=session_key,
            input_data={"url": _FOCUS_URL, "user_id": user_id, "keys": primary_keys},
            output_data=str(e),
            name="CFS Context API - PUT focus HTTP error",
        )
        return False

    except Exception as e:
        logger.warning("put_cfs_context_focus error for user=%s: %s", user_id, e)
        await create_log_async(
            session_key=session_key,
            input_data={"url": _FOCUS_URL, "user_id": user_id, "keys": primary_keys},
            output_data=str(e),
            name="CFS Context API - PUT focus exception",
        )
        return False
