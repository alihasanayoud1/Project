import logging
import os
from agents import function_tool
from typing import TypedDict
from channels.db import database_sync_to_async
from aiflow.core.database import get_user_guardrail_history_count, load_guardrails_from_db
from agents import function_tool, RunContextWrapper
from dataclasses import dataclass

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_PATH = os.path.join(BASE_DIR, "guardrail_dataset.json")

def safe_int(value) -> int:
    try:
        return int(value)
    except:
        return 0

def safe_str(value) -> str:
    if value is None:
        return ""
    return str(value)

def safe_get(obj, key):
    return obj.get(key) if isinstance(obj, dict) else None

def normalize_item(item: dict) -> dict:
    return {
        "id": safe_str(item.get("id")),
        "category": safe_str(item.get("category")),
        "subcategory": safe_str(item.get("subcategory")),
        "rule": safe_str(item.get("rule")),
        "guardrail_type": safe_str(item.get("guardrail_type")),
        "response_type": safe_str(item.get("response_type")),
        "risk_score": safe_int(item.get("risk_score")),
    }

class Guardrail(TypedDict):
    id: str
    category: str
    subcategory: str
    rule: str
    guardrail_type: str
    response_type: str
    severity_level: str

class GuardrailResult(TypedDict):
    no_match: bool

class ApplyResult(TypedDict):
    id: str
    rule: str
    category: str
    subcategory: str
    action: str
    response_type: str
    final_severity_level: str
    user_input: str

class ErrorResult(TypedDict):
    error: str
@dataclass
class UserContext:
    user_id: int
@function_tool
async def get_best_guardrail(
    ctx: RunContextWrapper[UserContext],
    category: str,
    subcategory: str,
    user_input: str
):
    try:
        logger.info("========== STEP 1 INPUT ==========")
        logger.info(f"category = {category}")
        logger.info(f"subcategory = {subcategory}")
        logger.info(f"user_input = {user_input}")
        logger.info("===================================")

        candidates = await database_sync_to_async(load_guardrails_from_db)(
            category=category,
            subcategory=subcategory
        )

        print(candidates)
        if not candidates:
            return {
                "no_match": True,
                "user_input": user_input
            }

        for candidate in candidates:
            candidate["guardrail_usage_count"] = (
                await database_sync_to_async(get_user_guardrail_history_count)(
                    user_id=ctx.context.user_id,
                    guardrail_id=candidate["id"]
                )
            )

        candidates.sort(
            key=lambda x: x["guardrail_usage_count"],
            reverse=True
        )

        logger.info(f"Candidates: {candidates}")
        return candidates

    except Exception as e:
        logger.exception("[STEP 1 ERROR]")
        return {
            "error": str(e)
        }

@function_tool
def apply_guardrail(guardrail: ApplyResult,user_input: str):
    try:
        logger.info("========== STEP 2 INPUT ==========")
        logger.info(f"guardrail = {guardrail}")
        logger.info(f"user_input = {user_input}")
        logger.info("===================================")

        if not guardrail or not isinstance(guardrail, dict):
            return {
                "no_guardrail_triggered": True,
                "user_input": user_input
            }

        result = {
            "selected_guardrail_id": safe_str(guardrail.get("id")),
            "rule": safe_str(guardrail.get("rule")),
            "category": safe_str(guardrail.get("category")),
            "subcategory": safe_str(guardrail.get("subcategory")),
            "action": safe_str(guardrail.get("guardrail_type")),
            "response_type": safe_str(guardrail.get("response_type")),
            "severity_level": safe_str(guardrail.get("final_severity_level")),
            "user_input": user_input
        }

        logger.info("========== STEP 2 OUTPUT ==========")
        logger.info(f"{result}")
        logger.info("===================================")

        return result

    except Exception as e:
        logger.error(f"[STEP 2 ERROR] {str(e)}")
        return {
            "error": str(e),
            "no_guardrail_triggered": True,
            "user_input": user_input
        }