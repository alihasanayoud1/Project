# aiflow/services/answer_api.py
from aiflow.core.database.log import create_log
import requests
import os
import time
import logging
logger = logging.getLogger(__name__)

ANSWER_API = os.getenv("ANSWER_API")
MAX_RETRIES = 3

def answer_api(user_id: int, session_id: str, question_id: int, result: dict) -> dict:
    headers = {
        "x-user-id": str(user_id),
        "x-session-id": str(session_id),
        "Content-Type": "application/json"
    }

    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.post(ANSWER_API, json=result, timeout=5, headers=headers)

            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", 2 ** attempt))
                logger.warning(f"answer_api 429 rate-limited (attempt {attempt}/{MAX_RETRIES}), retrying in {retry_after}s")
                time.sleep(retry_after)
                continue

            create_log(session_key=session_id, input_data=result, output_data=response.json(), name="Answer API")
            response.raise_for_status()
            return response.json()

        except requests.exceptions.HTTPError:
            raise
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last_error = e
            logger.warning(f"answer_api {type(e).__name__} (attempt {attempt}/{MAX_RETRIES}): {e}")
            if attempt < MAX_RETRIES:
                time.sleep(2 ** (attempt - 1))
                continue
        except Exception as e:
            logger.error(f"answer_api Error: {str(e)}")
            create_log(session_key=session_id, input_data=result, output_data=str(e), name="Answer API - Exception")
            return {"status": "error", "message": str(e)}

    logger.error(f"answer_api failed after {MAX_RETRIES} retries: {last_error}")
    create_log(session_key=session_id, input_data=result, output_data=str(last_error), name="Answer API - Exception")
    return {"status": "error", "message": str(last_error) if last_error else "max retries exceeded"}