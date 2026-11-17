import logging
import os
import re

from django.db import connections

from aiflow.core.database import create_log, get_sessions_grouped_by_user
from aiflow.core.database.profile import update_user_profile_from_tonemind
from aiflow.utils.engagement_cache import bump_kpi_version

from aiflow.models import Analysis, UserSession
from aiflow.workflow.agents.analysis.base_keys import AgentConfig, BatchMultiAgentRunner
from aiflow.workflow.agents.analysis.pydantic_config.awareness import SelfAwarenessProfile
from aiflow.workflow.agents.analysis.pydantic_config.emotional_rational import EmotionalRationalProfile
from aiflow.workflow.agents.analysis.pydantic_config.hemisphere import HemisphereProfile
from aiflow.workflow.agents.analysis.pydantic_config.mindest import MindsetProfile
from aiflow.workflow.agents.analysis.pydantic_config.profiling import UserInsightProfile
from aiflow.workflow.agents.analysis.pydantic_config.tonemind import UserPersonalityTone

from aiflow.workflow.prompts.analysis.awareness import BASE_PROMPT as AWARE_PROMPT
from aiflow.workflow.prompts.analysis.emotional_rational import BASE_PROMPT as EMO_PROMPT
from aiflow.workflow.prompts.analysis.hemisphere import BASE_PROMPT as HEMISPHERE_PROMPT
from aiflow.workflow.prompts.analysis.mindest import BASE_PROMPT as MIND_PROMPT
from aiflow.workflow.prompts.analysis.profiling import PROFILING_PROMPT
from aiflow.workflow.prompts.analysis.tonemind import BASE_PROMPT as TONEMIND_PROMPT

logger = logging.getLogger(__name__)

MODEL = os.getenv("MODEL")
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
    AgentConfig("Goals_Challenges", UserInsightProfile, PROFILING_PROMPT),
    AgentConfig("Tone Mind", UserPersonalityTone, TONEMIND_PROMPT),
]

def run_batch_agents(users_data):
    logger.info(f"Running batch for {len(users_data)} users")
    user_histories = {}
    for user, data in users_data.items():

        if not data["conversations"]:
            continue

        full_history = "\n".join(data["conversations"])
        user_histories[user] = {
            "history": full_history,
            "sessions": data["sessions"]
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

        for agent in AGENTS_NEW:
            agent_name = agent.name
            agent_results = results_new.get(agent_name, [])
            for idx, user in enumerate(user_order):
                if idx >= len(agent_results):
                    continue

                raw = agent_results[idx].get("raw")
                response_new = raw or None

                if not response_new:
                    continue

                analysis = Analysis.objects.create(
                    user=user,
                    name=agent_name,
                    response2=response_new,
                    numeric_score=_extract_numeric_score(response_new),
                )
                if agent_name == "Tone Mind":
                    try:
                        update_user_profile_from_tonemind(
                            user=user,
                            response_data=response_new
                        )
                    except Exception:
                        logger.warning(
                            "Failed updating Tone Mind profile for user %s",
                            user.id
                        )

                sessions = user_histories[user]["sessions"]
                for session in sessions:
                    session.analyses.add(analysis)

                UserSession.objects.filter(id__in=[s.id for s in sessions]).update(is_analyses=True)
    finally:
        try:
            bump_kpi_version()
        except Exception:
            logger.warning("Failed to bump KPI cache version after analysis batch")

    logger.info("Batch analysis (new agents only) completed")

def generate_analysis_for_sessions():
    """Cron entry. The `finally` clause releases the pool slot used by
    this short-lived process so it doesn't linger past the run — the
    analysis cron shares the psycopg_pool with the ASGI workers in this
    pod (Sentry CHAT-SERVICE-5).
    """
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