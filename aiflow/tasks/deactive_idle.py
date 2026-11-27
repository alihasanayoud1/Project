import logging
from aiflow.core.database import deactivate_inactive_sessions , create_log 
from aiflow.core.managers.classification import classify_session_sync
from celery import shared_task
import logging

from django.db import connections


logger = logging.getLogger(__name__)

DEFAULT_THRESHOLD_MINUTES = 30

def _close_out_overdue_suspended_sessions():
    """Suspended sessions whose scheduled close-out was lost (broker down,
    worker restart) are closed out here."""
    from aiflow.core.database.sessions import overdue_suspended_session_keys
    from aiflow.tasks.session_close import finalize_suspended_session

    try:
        keys = overdue_suspended_session_keys()
    except Exception:
        logger.exception("Could not list overdue suspended sessions")
        return
    for key in keys:
        finalize_suspended_session(key)
    if keys:
        logger.info("Closed out %s overdue suspended sessions", len(keys))


def _archive_expired_open_loops():
    """Open loops that faded away (a past interview, an old commitment) are
    archived, so they stop filling the user model."""
    from aiflow.core.database.user_model import archive_expired_open_loops

    try:
        count = archive_expired_open_loops()
    except Exception:
        logger.exception("Could not archive expired open loops")
        return
    if count:
        logger.info("Archived %s expired open loops", count)


@shared_task
def deactivate_sessions_cron():
    """Cron entry point. The `finally` clause releases the pool slot
    used by this crontab process so it doesn't linger past the run —
    short-lived cron processes share the psycopg_pool with the ASGI
    workers in this pod, and a leaked checkout was what produced the
    PoolTimeout in production (Sentry CHAT-SERVICE-4).
    """
    try:
        _close_out_overdue_suspended_sessions()
        _archive_expired_open_loops()
        session_keys = deactivate_inactive_sessions(threshold_minutes=DEFAULT_THRESHOLD_MINUTES)
        count = len(session_keys)
        logger.info(
            "Deactivate sessions CRON: %s inactive sessions deactivated successfully",
            count,
        )

        # These sessions never reach close_session, so classify them here or
        # they stay permanently untagged.
        classified = sum(1 for key in session_keys if classify_session_sync(key))

        # Same reason: idle sessions never reach close_session, so queue their
        # per-session analysis here. The task skips sessions that aren't ready.
        # Last session mood and session outcome are separate tasks, not personality agents.
        from aiflow.tasks.analysis import generate_analysis_for_session
        from aiflow.tasks.session_close import (
            record_last_session_mood,
            record_session_outcome,
        )
        for key in session_keys:
            try:
                generate_analysis_for_session.delay(key)
            except Exception:
                logger.warning("Failed to queue session analysis (session_key=%s)", key)
            try:
                record_last_session_mood.delay(key)
            except Exception:
                logger.warning("Failed to queue last session mood (session_key=%s)", key)
            try:
                record_session_outcome.delay(key)
            except Exception:
                logger.warning("Failed to queue session outcome (session_key=%s)", key)

        create_log(
            session_key=None,
            input_data={"threshold_minutes": DEFAULT_THRESHOLD_MINUTES},
            output_data={"deactivated_count": count, "classified_count": classified},
            log_type="CRON",
            name="Deactivate Sessions",
        )

        # Idle sessions never reach finalize_session_analysis, so the record
        # is queued on its own.
        for key in session_keys:
            try:
                from aiflow.tasks.session_close import record_session_record
                record_session_record.delay(key)
            except Exception:
                logger.warning("Failed to queue session record (session_key=%s)", key)

    except Exception as exc:
        logger.warning("Deactivate sessions CRON failed: %s", exc)
        create_log(
            session_key=None,
            input_data={"threshold_minutes": DEFAULT_THRESHOLD_MINUTES},
            output_data={"error": str(exc)},
            log_type="CRON_ERROR",
            name="Deactivate Sessions Failed",
        )
    finally:
        connections.close_all()
