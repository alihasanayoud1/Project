from celery import shared_task
import json
import logging
import re

from django.db import connections

from aiflow.ai_config import TEXT_MODEL
from aiflow.core.database import create_log, get_sessions_grouped_by_user
from aiflow.core.database.profile import update_user_profile_from_tonemind
from aiflow.core.external.profiling import push_analyses_to_profiling

from aiflow.models import Analysis, UserSession
from aiflow.utils.engagement_cache import bump_kpi_version
from aiflow.workflow.agents.analysis.accumulate import accumulate_enneagram
from aiflow.workflow.agents.analysis.base_keys import AgentConfig, BatchMultiAgentRunner
from aiflow.workflow.agents.analysis.pydantic_config.awareness import SelfAwarenessProfile
from aiflow.workflow.agents.analysis.pydantic_config.emotional_rational import EmotionalRationalProfile
from aiflow.workflow.agents.analysis.pydantic_config.enneagram import EnneagramProfile
from aiflow.workflow.agents.analysis.pydantic_config.hemisphere import HemisphereProfile
from aiflow.workflow.agents.analysis.pydantic_config.mindest import MindsetProfile
from aiflow.workflow.agents.analysis.pydantic_config.profiling import UserInsightProfile
from aiflow.workflow.agents.analysis.pydantic_config.tonemind import UserPersonalityTone

from aiflow.workflow.prompts.analysis.awareness import BASE_PROMPT as AWARE_PROMPT
from aiflow.workflow.prompts.analysis.emotional_rational import BASE_PROMPT as EMO_PROMPT
from aiflow.workflow.prompts.analysis.enneagram import BASE_PROMPT as ENNEAGRAM_PROMPT
from aiflow.workflow.prompts.analysis.hemisphere import BASE_PROMPT as HEMISPHERE_PROMPT
from aiflow.workflow.prompts.analysis.mindest import BASE_PROMPT as MIND_PROMPT
from aiflow.workflow.prompts.analysis.profiling import PROFILING_PROMPT
from aiflow.workflow.prompts.analysis.tonemind import BASE_PROMPT as TONEMIND_PROMPT

logger = logging.getLogger(__name__)

MODEL = TEXT_MODEL
_SCORE_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")

def _extract_numeric_score(raw):
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, dict):
        for k in ("score", "numeric_score", "value", "total", "overall"):
            v = raw.get(k)
            if isinstance(v, (int, float)):
                return float(v)
            if isinstance(v, str):
                m = _SCORE_RE.search(v)
                if m:
                    return float(m.group())
        return None
    if isinstance(raw, str):
        m = _SCORE_RE.search(raw)
        if m:
            return float(m.group())
    return None


AGENTS_NEW = [
    AgentConfig("Self Awareness", SelfAwarenessProfile, AWARE_PROMPT),
    AgentConfig("Emotional Rational Score", EmotionalRationalProfile, EMO_PROMPT),
    AgentConfig("Mindset Score", MindsetProfile, MIND_PROMPT),
    AgentConfig("Hemisphere Score", HemisphereProfile, HEMISPHERE_PROMPT),
    AgentConfig("Goals Challenges", UserInsightProfile, PROFILING_PROMPT),
    AgentConfig("Tone Mind", UserPersonalityTone, TONEMIND_PROMPT),
    AgentConfig("Enneagram Score", EnneagramProfile, ENNEAGRAM_PROMPT, use_previous_analysis=True),
]


def get_previous_analysis(user, agent_name):
    return (
        Analysis.objects
        .filter(user=user, name=agent_name)
        .order_by("-created_at")
        .first()
    )


def build_accumulated_response(user, agent_name, raw):
    """Merge the newest raw analysis into the user's previous accumulated result.

    Returns the accumulated dict to store in ``Analysis.response``. If there is no
    previous accumulated result, the new analysis becomes the initial one.
    """
    try:
        new_result = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning(
            "Accumulation: could not parse new result | agent=%s user=%s",
            agent_name, user.id,
        )
        return None

    if not isinstance(new_result, dict):
        return None

    previous = get_previous_analysis(user, agent_name)
    previous_response = previous.response if (previous and previous.response) else None

    try:
        return accumulate_enneagram(previous_response, new_result)
    except Exception:
        logger.warning(
            "Accumulation failed | agent=%s user=%s",
            agent_name, user.id, exc_info=True,
        )
        return new_result


def run_batch_agents(users_data):
    logger.info(f"Running batch for {len(users_data)} users")

    user_histories = {}
    for user, data in users_data.items():
        conversations = data.get("conversations") or []
        if not conversations:
            continue

        full_history = "\n".join(conversations)
        user_histories[user] = {
            "history": full_history,
            "sessions": data.get("sessions", [])
        }

    histories = []
    user_order = []

    for user, info in user_histories.items():
        histories.append(info["history"])
        user_order.append(user)

    try:
        if histories:
            runner_new = BatchMultiAgentRunner(AGENTS_NEW)
            results_new = runner_new.run(histories)
        else:
            results_new = {a.name: [] for a in AGENTS_NEW}

        all_analysis_objects = []
        all_session_ids = set()

        for agent in AGENTS_NEW:
            agent_name = agent.name
            agent_results = results_new.get(agent_name, [])

            for idx, user in enumerate(user_order):
                if idx >= len(agent_results):
                    continue

                raw = agent_results[idx].get("raw")
                if not raw:
                    continue

                accumulated_response = {}
                if agent.use_previous_analysis:
                    accumulated = build_accumulated_response(user, agent_name, raw)
                    if accumulated is not None:
                        accumulated_response = accumulated

                analysis_obj = Analysis(
                    user=user,
                    name=agent_name,
                    response=accumulated_response,
                    response2=raw,
                    numeric_score=_extract_numeric_score(raw),
                )
                all_analysis_objects.append(analysis_obj)

                if agent_name == "Tone Mind":
                    try:
                        update_user_profile_from_tonemind(
                            user=user,
                            response_data=raw
                        )

                    except Exception:
                        logger.warning(
                            "Failed updating Tone Mind profile for user %s",
                            user.id
                        )

                sessions = user_histories[user]["sessions"]
                all_session_ids.update(session.id for session in sessions)
                analysis_obj._sessions = sessions

        created_analyses = Analysis.objects.bulk_create(all_analysis_objects)

        for analysis in created_analyses:
            sessions = getattr(analysis, "_sessions", [])
            if sessions:
                analysis.sessions.add(*sessions)

        if all_session_ids:
            UserSession.objects.filter(
                id__in=list(all_session_ids)
            ).update(is_analyses=True)

        try:
            push_analyses_to_profiling(created_analyses)
        except Exception:
            logger.warning("Failed to push analyses to profiling", exc_info=True)

    finally:
        try:
            bump_kpi_version()
        except Exception:
            logger.warning("Failed to bump KPI cache version after analysis batch")

    logger.info("Batch analysis (optimized) completed")
    
@shared_task
def generate_analysis_for_sessions():
    logger.info("CRON analysis started")
    try:
        users_data = get_sessions_grouped_by_user()
        if users_data:
            run_batch_agents(users_data)
        else:
            logger.info("No data for Analysis Cron")
        logger.info("CRON analysis finished")
        create_log(
            session_key=None,
            input_data=None,
            output_data={"output": "CRON analysis finished"},
            log_type="CRON",
            name="Analysis Sessions",
        )

    except Exception as exc:
        logger.warning("CRON failed: %s", exc)
        create_log(
            session_key=None,
            input_data=None,
            output_data={"error": str(exc)},
            log_type="CRON_ERROR",
            name="Analysis Sessions",
        )
    finally:
        connections.close_all()