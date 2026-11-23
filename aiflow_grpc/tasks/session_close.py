import logging

from celery import shared_task
from django.db import connections
from django.utils import timezone

from aiflow.core.database.sessions import fetch_history_sync, save_session_analysis_sync
from aiflow.core.database.topics import save_session_topics_sync
from aiflow.core.database.user_model import apply_session_synthesis, synthesis_context
from aiflow.core.external.backend import trigger_kpi_calculation
from aiflow.core.managers.classification import classify_conversation
from aiflow.models import UserSession
from aiflow.workflow.agents.base.scoring_conv.extract_facets import is_content_filter_error
from aiflow.workflow.agents.base.scoring_conv.flow import analyze_and_score_conversation
from aiflow.workflow.agents.base.session_synthesis import SessionSynthesis

logger = logging.getLogger(__name__)


@shared_task
def finalize_session_analysis(session_key: str):
    """Classification and coverage scoring for a session that has already closed.

    Runs off the WebSocket disconnect path so the consumer and its audio buffers
    are released before these model calls start.
    """
    try:
        try:
            session = UserSession.objects.select_related("user").get(
                session_key=session_key
            )
        except UserSession.DoesNotExist:
            logger.warning(
                "Session no longer exists, skipping analysis (session_key=%s)",
                session_key,
            )
            return

        conversation_text, messages = fetch_history_sync(session_key)
        if not messages:
            logger.info("No history to analyse (session_key=%s)", session_key)
            return

        # The first turn is the synthetic opening; every consumer drops it.
        turns = messages[1:]

        # The most recent real turn in the conversation -- the Answer produced
        # by scoring this conversation gets linked to this History row.
        # NOTE: adjust the key name below ("id") to whatever fetch_history_sync
        # actually puts in each message dict for the History row's primary key.
        last_history_id = turns[-1].get("id") if turns else None

        if turns and last_history_id is None:
            logger.warning(
                "Could not determine history_id from last turn, keys=%s (session_key=%s)",
                list(turns[-1].keys()) if turns else None,
                session_key,
            )

        try:
            # messages still includes the opening row. Classification builds
            # its own text and drops that row plus any harmful row.
            analysis_result, classification = classify_conversation(
                conversation_text, messages
            )
        except Exception:
            logger.exception("Classification failed (session_key=%s)", session_key)
            analysis_result, classification = None, None

        coverage_conversation = "".join(
            f"User: {msg['user_text']}\nAssistant: {msg['assistant_text']}\n\n"
            for msg in turns
            if not msg["is_gettoknowyou"]
        )

        try:
            analyze_and_score_conversation(
                user=session.user,
                conversation=coverage_conversation,
                session=session,
                history_id=last_history_id,
            )
        except Exception as exc:
            if is_content_filter_error(exc):
                # Azure refused the transcript (usually a false-positive
                # jailbreak hit on the user's own words). Nothing to retry.
                logger.warning(
                    "Coverage scoring skipped, prompt hit Azure content filter (session_key=%s)",
                    session_key,
                )
            else:
                logger.exception("Coverage scoring failed (session_key=%s)", session_key)
        else:
            # The session's answers are now in profiling, so a KPI recalc
            # will reflect them. Separate task so session close never waits on it.
            try:
                trigger_kpi_calculation_task.delay(session.user.id, session_key)
            except Exception:
                logger.exception("Failed to queue KPI trigger (session_key=%s)", session_key)

        save_session_analysis_sync(session_key, analysis_result)

        if classification is not None:
            save_session_topics_sync(session_key, classification)

        synthesize_session(session, turns)

        logger.info("Session analysis finished (session_key=%s)", session_key)

    finally:
        connections.close_all()


def synthesize_session(session, turns):
    """Session-end user-model update (Orchestration §13). Failures are
    logged; the rest of the analysis is already saved."""
    conversation = "".join(
        f"User: {msg.get('user_text') or ''}\nKAION: {msg.get('assistant_text') or ''}\n\n"
        for msg in turns
    )
    try:
        synthesis = SessionSynthesis().synthesize(
            conversation,
            synthesis_context(session.user_id),
            timezone.now().date().isoformat(),
        )
    except Exception:
        logger.exception("Session synthesis failed (session_key=%s)", session.session_key)
        return
    if synthesis is None:
        return

    try:
        counts = apply_session_synthesis(session.user_id, synthesis, session=session)
    except Exception:
        logger.exception("Applying session synthesis failed (session_key=%s)", session.session_key)
        counts = None

    UserSession.objects.filter(pk=session.pk).update(
        session_synthesis={**synthesis, "applied": counts},
    )
    logger.info(
        "Session synthesis applied (session_key=%s meaningful=%s counts=%s)",
        session.session_key, synthesis.get("meaningful"), counts,
    )


@shared_task
def trigger_kpi_calculation_task(user_id: int, session_key: str = None):
    """Fire-and-forget KPI recalculation on the backend; failures are only logged."""
    try:
        trigger_kpi_calculation(user_id, session_key)
    finally:
        connections.close_all()