# aiflow/core/external/profiling.py
import json
import logging
import os
import time

import requests

from aiflow.core.database import create_log
from aiflow.serializers import ANALYSIS_MAP, analysis_type

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
USERS_PER_BATCH = int(os.getenv("PROFILING_ANALYSES_BATCH_SIZE", "50"))

def _resolve_base_url() -> str:
    explicit = os.getenv("PROFILING_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")

    rec_url = os.getenv("RECOMMENDATION_URL")
    idx = rec_url.find("/recommendations")

    if idx != -1:
        return rec_url[:idx]
    return rec_url.rstrip("/")


_BASE_URL = _resolve_base_url()
_ANALYSES_URL = f"{_BASE_URL}/conversation-profile/analyses"


def _serialize_analysis(analysis) -> dict | None:
    analysis_key = ANALYSIS_MAP.get(analysis.name)
    if not analysis_key:
        return None

    raw = analysis.response2
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}

    acc = analysis.response
    if isinstance(acc, str):
        try:
            acc = json.loads(acc)
        except Exception:
            acc = {}

    created_at = analysis.created_at
    return {
        "id": analysis.id,
        "userId": analysis.user_id,
        "analysisKey": analysis_key,
        "analysisType": analysis_type(getattr(analysis, "source", None)),
        "createdAt": created_at.isoformat() if created_at else None,
        "basePromptResult": raw,
        "accumulatedResult": acc,
    }


def _group_by_user(analyses) -> list[dict]:
    users: dict[int, dict] = {}

    for analysis in analyses:
        item = _serialize_analysis(analysis)
        if item is None:
            continue

        user_bucket = users.setdefault(analysis.user_id, {})
        user_bucket.setdefault(item["analysisKey"], []).append(item)

    return [
        {"userId": user_id, "analyses": analyses_by_key}
        for user_id, analyses_by_key in users.items()
    ]

def _post_batch(users_batch: list[dict]) -> bool:
    payload = {"users": users_batch}

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.post(_ANALYSES_URL, json=payload, timeout=15)

            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", 2 ** attempt))
                logger.warning(
                    "push_analyses_to_profiling 429 rate-limited (attempt %s/%s), retrying in %ss",
                    attempt, MAX_RETRIES, retry_after,
                )
                time.sleep(retry_after)
                continue

            response.raise_for_status()
            create_log(
                session_key=None,
                input_data={"user_count": len(users_batch)},
                output_data={"status_code": response.status_code},
                log_type="CRON",
                name="Goals_Challenges Analyses Push",
            )
            return True

        except requests.exceptions.HTTPError as e:
            logger.warning("push_analyses_to_profiling HTTP error: %s", e)
            create_log(
                session_key=None,
                input_data={"user_count": len(users_batch)},
                output_data=str(e),
                log_type="CRON_ERROR",
                name="Goals_Challenges Analyses Push - HTTP error",
            )
            return False

        except Exception as e:
            logger.warning("push_analyses_to_profiling error: %s", e)
            create_log(
                session_key=None,
                input_data={"user_count": len(users_batch)},
                output_data=str(e),
                log_type="CRON_ERROR",
                name="Goals_Challenges Analyses Push - Exception",
            )
            return False

    logger.error("push_analyses_to_profiling failed after %s retries due to rate limiting", MAX_RETRIES)
    create_log(
        session_key=None,
        input_data={"user_count": len(users_batch)},
        output_data="429 max retries exceeded",
        log_type="CRON_ERROR",
        name="Goals_Challenges Analyses Push - Exception",
    )
    return False


def push_analyses_to_profiling(analyses) -> None:
    
    users_payload = _group_by_user(analyses)
    if not users_payload:
        return

    for i in range(0, len(users_payload), USERS_PER_BATCH):
        _post_batch(users_payload[i:i + USERS_PER_BATCH])
