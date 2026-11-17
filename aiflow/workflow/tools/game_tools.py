import logging
from dataclasses import dataclass
from agents import function_tool, RunContextWrapper
from aiflow.core.managers.recommendation import fetch_next_recommendation
from aiflow.core.database import find_closest_game
logger = logging.getLogger(__name__)


@dataclass
class ToolContext:
    session_id: str
    user_id: str


def extract_games(recommendation: dict) -> list:
    games = (
        recommendation
        .get("game", {})
        .get("recommendation", {})
        .get("games", [])
    )

    return [
        {
            "key": game.get("key"),
            "name": game.get("name"),
            "description": game.get("description"),
            "image": game.get("image"),
        }
        for game in games
    ]


def extract_metadata(recommendation: dict) -> dict:
    game_data = recommendation.get("game", {})
    guidance = recommendation.get("conversationGuidance", {})

    return {
        "should_recommend": game_data.get("shouldRecommend"),
        "confidence": game_data.get("profileConfidence"),
        "instructions": guidance.get("instructions", []),
        "reasons": guidance.get("reasons", []),
    }


def build_response(recommendation: dict, must_do: str, next_step_override: str = None):
    return {
        "nextStep": next_step_override or recommendation.get("nextStep"),
        "must_do": must_do,
        "games": extract_games(recommendation),
    }


def map_next_step_to_action(next_step: str):
    mapping = {
        "NORMAL_CONVERSATION": ("continue normal conversation about brain health", None),
        "ASK_TEST_QUESTION": ("continue the get-to-know flow", "Start Topic (get to know you)"),
        "RECOMMEND_GAME": ("offer a game", None),
    }
    return mapping.get(next_step, ("continue normal conversation", None))


# @function_tool
# async def fetch_game(
#     ctx: RunContextWrapper[ToolContext],
#     user_signal: str = "neutral",
# ) -> dict:
#     try:
#         logger.info("--- fetch_game ---")
#         session_id = ctx.context.session_id
#         user_id = ctx.context.user_id
#         recommendation = await fetch_next_recommendation(
#             session_key=session_id,
#             user_id=user_id,
#             extended=0,
#             next_step_hint="game",
#             user_signal=user_signal,
#         )

#         next_step = recommendation.get("nextStep")
#         must_do, next_step_override = map_next_step_to_action(next_step)

#         response = build_response(
#             recommendation,
#             must_do,
#             next_step_override,
#         )

#         logger.info(response)
#         return response

#     except Exception as e:
#         logger.exception("[fetch_game ERROR]")
#         return {}

@function_tool
async def fetch_game(
    ctx: RunContextWrapper[ToolContext],
    user_signal: str,
) -> dict:
    try:
        logger.info("--- fetch_game ---")
        logger.info("user_signal=%s", user_signal)

        games, exact_match = await find_closest_game(user_signal)

        if not games:
            logger.warning(
                "No suitable games found for user_signal=%s",
                user_signal,
            )
            return {}

        response_games = []

        for game in games:
            game_data = {
                "game_index": game.game_index,

                "title": game.title,
                "description": game.description,
                "link": game.link,
                "platforms": game.platforms,

                "recommended_for": game.recommended_for,
                "may_help_with": game.may_help_with,
                "cognitive_skills": game.cognitive_skills,

                "game_key": game.game_key,
                "json_skills": game.json_skills,

                "image_icon": game.image_icon,

                "title_en": game.title_en,
                "title_es": game.title_es,

                "description_en": game.description_en,
                "description_es": game.description_es,

                "distance": float(game.distance),
            }

            response_games.append(game_data)

            logger.info(
                "Selected game: index=%s title=%s key=%s distance=%s",
                game.game_index,
                game.title,
                game.game_key,
                game.distance,
            )

        response = {
            "games": response_games,
            "exact_match": exact_match,
        }

        logger.info("Games response: %s", response)

        return response

    except Exception:
        logger.exception("[fetch_game ERROR]")
        return {}

@function_tool
async def submit_game(
    ctx: RunContextWrapper[ToolContext],
    game_key: str,
    game_name: str,
    game_description: str,
    game_image: str,
) -> dict:
    try:
        return {
            "event": "GAME_SELECTED",
            "game": {
                "key": game_key,
                "name": game_name,
                "description": game_description,
                "image": game_image,
            },
            "context": {
                "session_id": ctx.context.session_id,
                "user_id": ctx.context.user_id,
            },
        }

    except Exception as e:
        logger.exception("[submit_game ERROR]")
        return {}