from celery import shared_task
import json
import logging
import os
import re

from django.db import connections

from aiflow.core.database import (
    create_log,
    get_session_analysis_data,
    get_sessions_grouped_by_user,
)
from aiflow.core.database.profile import update_user_profile_from_tonemind
from aiflow.core.external.profiling import push_analyses_to_profiling

from aiflow.models import Analysis, AnalysisSource, UserSession
from aiflow.utils.engagement_cache import bump_kpi_version
from aiflow.workflow.agents.analysis.accumulate import accumulate_enneagram
from aiflow.workflow.agents.analysis.base_keys import (
    AgentConfig,
    BatchMultiAgentRunner,
    DirectMultiAgentRunner,
)
from aiflow.workflow.agents.analysis.pydantic_config.awareness import SelfAwarenessProfile
from aiflow.workflow.agents.analysis.pydantic_config.emotional_rational import EmotionalRationalProfile
from aiflow.workflow.agents.analysis.pydantic_config.enneagram import EnneagramProfile
from aiflow.workflow.agents.analysis.pydantic_config.hemisphere import HemisphereProfile
from aiflow.workflow.agents.analysis.pydantic_config.mindest import MindsetProfile
from aiflow.workflow.agents.analysis.pydantic_config.profiling import UserInsightProfile
from aiflow.workflow.agents.analysis.pydantic_config.tonemind import UserPersonalityTone

from aiflow.workflow.prompts.analysis.awareness import BASE_PROMPT as AWARE_PROMPT
from aiflow.workflow.prompts.analysis.emotional_rational import BASE_PROMPT as EMO_PROMPT
from aiflow.workflow.prompts.analysis.enneagram import (
    BASE_PROMPT as ENNEAGRAM_PROMPT,
    get_enneagram_prompt,
)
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


_ANALYSIS_MODEL = os.getenv("BATCHING_MODEL") or os.getenv("MODEL")

AGENTS_NEW = [
    AgentConfig("Self Awareness", SelfAwarenessProfile, AWARE_PROMPT),
    AgentConfig("Emotional Rational Score", EmotionalRationalProfile, EMO_PROMPT),
    AgentConfig("Mindset Score", MindsetProfile, MIND_PROMPT),
    AgentConfig("Hemisphere Score", HemisphereProfile, HEMISPHERE_PROMPT),
    AgentConfig("Goals Challenges", UserInsightProfile, PROFILING_PROMPT),
    AgentConfig("Tone Mind", UserPersonalityTone, TONEMIND_PROMPT),
    AgentConfig(
        "Enneagram Score",
        EnneagramProfile,
        get_enneagram_prompt(_ANALYSIS_MODEL),
        use_previous_analysis=True,
    ),
]


def get_previous_analysis(user, agent_name, source=AnalysisSource.DAILY):
    # Each source accumulates on its own: the cron re-analyses the same
    # conversations the session path already saw, so mixing them would
    # count those conversations twice.
    return (
        Analysis.objects
        .filter(user=user, name=agent_name, source=source)
        .order_by("-created_at")
        .first()
    )


def build_accumulated_response(user, agent_name, raw, source=AnalysisSource.DAILY):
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

    previous = get_previous_analysis(user, agent_name, source)
    previous_response = previous.response if (previous and previous.response) else None

    try:
        return accumulate_enneagram(previous_response, new_result)
    except Exception:
        logger.warning(
            "Accumulation failed | agent=%s user=%s",
            agent_name, user.id, exc_info=True,
        )
        return new_result


def run_luna_nightly_agents(histories, model_name=None):
    """Temporary nightly runner for gpt-6-luna (direct parallel calls per user history)
    until gpt-6-luna is available on Azure Global-Batch."""
    target_model = model_name or os.getenv("BATCHING_MODEL") or os.getenv("MODEL")
    runner = DirectMultiAgentRunner(AGENTS_NEW, model_name=target_model)
    return runner.run_histories(histories)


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
            # TEMPORARY LUNA FALLBACK: Until gpt-6-luna is available on Azure Global-Batch,
            # route nightly cron through DirectMultiAgentRunner when BATCHING_MODEL/MODEL is Luna
            # (or ANALYSIS_USE_DIRECT_FOR_CRON=true). Remove this branch once Luna Batch is live.
            cron_model = os.getenv("BATCHING_MODEL") or os.getenv("MODEL") or ""
            use_direct_cron = (
                os.getenv("ANALYSIS_USE_DIRECT_FOR_CRON", "false").lower() == "true"
                or "luna" in cron_model.lower()
            )
            if use_direct_cron:
                results_new = run_luna_nightly_agents(histories, cron_model or None)
            else:
                runner_new = BatchMultiAgentRunner(AGENTS_NEW)
                results_new = runner_new.run(histories)
        else:
            results_new = {a.name: [] for a in AGENTS_NEW}

        save_agent_results(
            user_order, user_histories, results_new, source=AnalysisSource.DAILY
        )

    finally:
        try:
            bump_kpi_version()
        except Exception:
            logger.warning("Failed to bump KPI cache version after analysis batch")

    logger.info("Batch analysis (optimized) completed")


# Which UserSession flag each source sets once its analysis is saved.
_SESSION_FLAG_BY_SOURCE = {
    AnalysisSource.DAILY: "is_analyses",
    AnalysisSource.SESSION: "is_session_analyses",
}


def save_agent_results(user_order, user_histories, results_new, source):
    """Persist runner output (batch or direct) as Analysis rows tagged with
    ``source``, link them to their sessions, set that source's session flag
    and push them to profiling.

    ``results_new[agent_name][idx]`` belongs to ``user_order[idx]``.
    """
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
                accumulated = build_accumulated_response(user, agent_name, raw, source)
                if accumulated is not None:
                    accumulated_response = accumulated

            analysis_obj = Analysis(
                user=user,
                name=agent_name,
                source=source,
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
        ).update(**{_SESSION_FLAG_BY_SOURCE[source]: True})

    try:
        push_analyses_to_profiling(created_analyses)
    except Exception:
        logger.warning("Failed to push analyses to profiling", exc_info=True)

    return created_analyses


def run_session_agents(users_data):
    """Same agents and same saving as ``run_batch_agents`` but for one
    session, with direct (non-batch) model calls."""
    user_histories = {}
    for user, data in users_data.items():
        conversations = data.get("conversations") or []
        if conversations:
            user_histories[user] = {
                "history": "\n".join(conversations),
                "sessions": data.get("sessions", []),
            }

    if not user_histories:
        return []

    # One session -> one user -> one history.
    user, info = next(iter(user_histories.items()))
    try:
        results = DirectMultiAgentRunner(AGENTS_NEW).run(info["history"])
        return save_agent_results(
            [user], {user: info}, results, source=AnalysisSource.SESSION
        )
    finally:
        try:
            bump_kpi_version()
        except Exception:
            logger.warning("Failed to bump KPI cache version after session analysis")


@shared_task(acks_late=True)
def generate_analysis_for_session(session_key: str):
    """Run the per-user analyses for a single session right after it closes."""
    logger.info("Session analysis started (session_key=%s)", session_key)
    try:
        users_data = get_session_analysis_data(session_key)
        if not users_data:
            logger.info(
                "Session not eligible for analysis or already analysed (session_key=%s)",
                session_key,
            )
            return

        created = run_session_agents(users_data)
        logger.info(
            "Session analysis finished (session_key=%s analyses=%s)",
            session_key, len(created),
        )
        create_log(
            session_key=session_key,
            input_data=None,
            output_data={"output": "Session analysis finished", "analyses": len(created)},
            log_type="TASK",
            name="Analysis Session",
        )

    except Exception as exc:
        logger.exception("Session analysis failed (session_key=%s)", session_key)
        create_log(
            session_key=session_key,
            input_data=None,
            output_data={"error": str(exc)},
            log_type="TASK_ERROR",
            name="Analysis Session",
        )
    finally:
        connections.close_all()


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