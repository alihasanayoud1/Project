from agents import function_tool, RunContextWrapper

from channels.db import database_sync_to_async
import logging

from aiflow.core.managers.evalute import AnswerManager
from aiflow.core.managers.recommendation import fetch_next_recommendation
from aiflow.core.database import update_num_last_question, get_num_last_question
from aiflow.utils.semantic_search import search_all_history
import os
from dataclasses import dataclass

@dataclass
class UserContext:
    user_id: int
    session_id: str
logger = logging.getLogger(__name__)

USING_RECOMMENDATION = os.getenv("USING_RECOMMENDATION", "false").lower() == "true"
MAX_QUESTION = int(os.getenv("MAX_QUESTION", "4"))
evalute_agent = AnswerManager()

TOPIC_FIDELITY_GUIDANCE = (
    "`topic` is the exact questionnaire statement the user's answer will be "
    "scored against. Ask about THAT behaviour, feeling or preference in "
    "natural words; do not swap it for a related theme. Use `memory` only to "
    "connect the question to the user's life, never to change what is asked."
)

def extract_category_and_trait(key: str):
    parts = key.split(":")
    if len(parts) < 3:
        raise ValueError(f"Invalid key format: {key}")

    category = parts[1]
    trait = parts[2]
    return category, trait

def build_response(recommendation: dict, must_do: str, next_step_override: str = None, answer_id=None):
    return {
        "nextStep": next_step_override or recommendation.get("nextStep"),
        "must_do": must_do,
        "instructions": recommendation.get("conversationGuidance", {}).get("instructions", []),
        # Always carried through so websocket.py can extract session.answer_id
        # regardless of which return path submit_answer takes.
        "response": {"answer_id": answer_id},
    }

def map_next_step_to_action(next_step: str):
    mapping = {
        "NORMAL_CONVERSATION": ("continue normal conversation about brain health", None),
        "ASK_TEST_QUESTION": ("continue the get-to-know flow", "Start Topic (get to know you)"),
        "RECOMMEND_GAME": ("offer a game", None),
    }

    return mapping.get(next_step, ("continue normal conversation", None))

@function_tool
async def fetch_topic(
    ctx: RunContextWrapper[UserContext],
    conversation_topic: str
) -> dict:
    try:
        response = await database_sync_to_async(evalute_agent.fetch_next_question)(ctx.context.user_id, conversation_topic)
        if response["status"] == "finished":
            return {"status": "finished", "response": "No more get-to-know topics for now. Return to normal conversation naturally."}
        
        else:
            result = await search_all_history(ctx.context.user_id, response["mainQuestion"], exclude_session_key=ctx.context.session_id)
            # "topic" is the exact questionnaire item the answer is scored
            # against, not a theme -- the guidance keeps KAION from drifting
            # to a neighbouring subject when it rephrases it.
            return {
                "id": response["id"],
                "topic": response["mainQuestion"],
                "guidance": TOPIC_FIDELITY_GUIDANCE,
                "memory": result
            }

    except Exception as e:
            logger.warning(f"[fetch_topic ERROR]: {e}")
            return 

@function_tool
async def submit_answer(
    ctx: RunContextWrapper[UserContext],
    question_id: int, answer_text: str, topic: str ) -> dict:
    try:
        # An empty answer would be scored as if the user had answered.
        if not (answer_text or "").strip():
            return {
                "status": "not_saved",
                "message": (
                    "Nothing was saved: there is no answer from the user yet. "
                    "Wait for the user's reply. If they decline or don't know, "
                    "submit answer_text=\"skip\"."
                ),
            }
        await update_num_last_question(ctx.context.session_id, reset=False)
        response = await database_sync_to_async(evalute_agent.submit_answer)(ctx.context.user_id, ctx.context.session_id, question_id, answer_text, topic)

        # Extracted once, up front, so every return path below can carry it --
        # this used to only exist in the final "else" branch, which meant
        # history rows never got linked to the answer whenever the checkpoint
        # or USING_RECOMMENDATION branch fired instead.
        answer_id = response.get("answer_id")

        count = await get_num_last_question(ctx.context.session_id)
        if count >= MAX_QUESTION:
            await update_num_last_question(ctx.context.session_id, reset=True)
            return {
                "status": "checkpoint",
                "message": (
                    "Do NOT continue automatically, and do NOT mention any 'checkpoint', "
                    "'limit', or 'threshold' to the user. Ask them naturally, like a person, "
                    "whether they'd like to keep exploring or switch to something else. "
                    "End your reply with one direct question, for example \"Want to keep "
                    "going with this, or switch to something else?\", never a statement "
                    "or a suggestion for later. "
                    "If they agree, continue with a new topic (call fetch_topic). "
                    "If they decline or seem reluctant, return to normal conversation."
                ),
                "response": {"answer_id": answer_id},
            }

        if USING_RECOMMENDATION:
            recommendation = await fetch_next_recommendation(
                ctx.context.session_id,
                ctx.context.user_id,
                extended=0,
                next_step_hint="auto",
                user_signal="natural"
            )

            next_step = recommendation.get("nextStep")
            must_do, next_step_override = map_next_step_to_action(next_step)

            return build_response(recommendation, must_do, next_step_override, answer_id=answer_id)

        else:
            result = await search_all_history(ctx.context.user_id, response["mainQuestion"], exclude_session_key=ctx.context.session_id)
            return {
                "status": "ok",
                "next_action": "continue to the next topic",
                "memory": result,
                "response": {
                    "answer_id": answer_id
                }
            }

    except Exception as e:
        logger.warning(f"[submit_answer ERROR]: {e}")
        return {}