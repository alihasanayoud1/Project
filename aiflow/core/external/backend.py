# aiflow/services/evaluate_api.py
import os
import requests
from aiflow.core.database import create_log

EVALUATE_API = os.getenv("EVALUATE_API")
EVALUATE_TOKEN = os.getenv("EVALUATE_TOKEN")
import logging
logger = logging.getLogger(__name__)

def evaluate_api(
    user_id: int,
    question_id: int = -1,
    index: str = "",
    session_id: str = "default_session",
    answer_text: str = "skip",
    api_url: str = EVALUATE_API,
    api_token: str = EVALUATE_TOKEN
) -> dict:  

    try:
        logger.info("Start /evaluate API")
        if question_id != -1:
            payload = {
                "user_id": user_id,
                "question_id": int(question_id),
                "answer": answer_text if answer_text == "skip" else str(index)
            }

        else:
            payload = {"user_id": user_id,}

        response = requests.post(
            EVALUATE_API,
            headers={
                "Content-Type": "application/json",
                "X-Internal-Token": EVALUATE_TOKEN
            },
            json=payload,
            timeout=5
        )

        if question_id != -1:
            create_log(session_key=session_id, input_data=payload, output_data=response.json(),
                    name="Evaluate API" if answer_text != "skip" else "Evaluate API - Skip")

        response.raise_for_status()
        return response.json()

    except requests.RequestException as e:
        logger.info(f"evaluate_api Error: {str(e)}")
        create_log(session_key=session_id, input_data=payload, output_data=str(e), name="Evaluate API - Exception")
        return {"status": "none" }


BACKEND_BASE_URL = os.getenv("BACKEND_BASE_URL", "").rstrip("/")
# Same X-Internal-Token the evaluate API uses, unless a dedicated one is set.
INTERNAL_API_TOKEN = os.getenv("INTERNAL_API_TOKEN") or EVALUATE_TOKEN


def trigger_kpi_calculation(user_id: int, session_key: str = None) -> bool:
    """Ask the backend to recalculate the user's KPIs. Fire-and-forget:
    never raises, only logs failures. Returns True on 200/202."""
    if not BACKEND_BASE_URL or not INTERNAL_API_TOKEN:
        logger.warning(
            "KPI trigger skipped: BACKEND_BASE_URL or INTERNAL_API_TOKEN not set (user_id=%s)",
            user_id,
        )
        return False

    url = f"{BACKEND_BASE_URL}/api/kpi-results/trigger/"
    payload = {"user_id": user_id, "sessionId": session_key}

    try:
        response = requests.post(
            url,
            headers={
                "Content-Type": "application/json",
                "X-Internal-Token": INTERNAL_API_TOKEN,
            },
            json=payload,
            timeout=5,
        )
    except requests.RequestException as e:
        logger.warning("KPI trigger request failed (user_id=%s): %s", user_id, e)
        create_log(session_key=session_key, input_data=payload, output_data=str(e), name="KPI Trigger - Exception")
        return False

    if response.status_code in (200, 202):
        logger.info("KPI trigger accepted (user_id=%s status=%s)", user_id, response.status_code)
        create_log(session_key=session_key, input_data=payload,
                   output_data={"status_code": response.status_code}, name="KPI Trigger")
        return True

    logger.warning(
        "KPI trigger rejected (user_id=%s status=%s body=%s)",
        user_id, response.status_code, response.text[:500],
    )
    create_log(session_key=session_key, input_data=payload,
               output_data={"status_code": response.status_code, "body": response.text[:500]},
               name="KPI Trigger - Failed")
    return False


def sync_talk_activity(payload: dict) -> bool:
    """Send one user's daily talk activity to the backend (Brain Fitness Score).
    Never raises, only logs failures. Returns True on any 2xx."""
    user_id = payload.get("user_id")
    if not BACKEND_BASE_URL or not INTERNAL_API_TOKEN:
        logger.warning(
            "Talk activity sync skipped: BACKEND_BASE_URL or INTERNAL_API_TOKEN not set (user_id=%s)",
            user_id,
        )
        return False

    url = f"{BACKEND_BASE_URL}/api/talk-activity/sync/"

    try:
        response = requests.post(
            url,
            headers={
                "Content-Type": "application/json",
                "X-Internal-Token": INTERNAL_API_TOKEN,
            },
            json=payload,
            timeout=5,
        )
    except requests.RequestException as e:
        logger.warning("Talk activity sync request failed (user_id=%s): %s", user_id, e)
        create_log(session_key=None, input_data=payload, output_data=str(e), name="Talk Activity Sync - Exception")
        return False

    if response.ok:
        return True

    logger.warning(
        "Talk activity sync rejected (user_id=%s status=%s body=%s)",
        user_id, response.status_code, response.text[:500],
    )
    create_log(session_key=None, input_data=payload,
               output_data={"status_code": response.status_code, "body": response.text[:500]},
               name="Talk Activity Sync - Failed")
    return False