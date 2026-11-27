import logging
from datetime import datetime, timedelta, timezone as dt_timezone

from celery import shared_task
from django.db import connections
from django.db.models import Q
from django.utils import timezone

from aiflow.core.database.sessions import fetch_history_sync, save_session_analysis_sync
from aiflow.core.database.topics import save_session_topics_sync
from aiflow.core.database.user_model import apply_session_synthesis, synthesis_context
from aiflow.core.external.backend import trigger_kpi_calculation
from aiflow.core.managers.classification import classify_conversation
from aiflow.models import EventStatus, SmartEvent, UserSession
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

        # Last session mood is its own step. A failure here leaves the session
        # unchanged and the rest of session close still runs.
        try:
            from aiflow.workflow.last_session_mood import save as save_last_session_mood

            save_last_session_mood(session, messages)
        except Exception:
            logger.exception("Last session mood failed (session_key=%s)", session_key)

        # Emotional change and follow-up are one step with two model calls.
        # A failure in one field leaves that field unchanged and the other
        # still runs. The rest of session close still runs.
        try:
            from aiflow.workflow.session_outcome import save as save_session_outcome

            save_session_outcome(session, messages)
        except Exception:
            logger.exception("Session outcome failed (session_key=%s)", session_key)

        # First, because the user's next session reads it and the steps below
        # are slow.
        synthesize_session(session, turns)

        # Also early: the next session's opening reads the user's plans.
        extract_missed_smart_events(session, turns)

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
            # Pick up the recalculated KPIs once the backend is done.
            try:
                from aiflow.tasks.profile_snapshot import AFTER_SESSION_DELAY_SECONDS, refresh_profile_snapshot
                refresh_profile_snapshot.apply_async(
                    (session.user.id, session_key), countdown=AFTER_SESSION_DELAY_SECONDS,
                )
            except Exception:
                logger.exception("Failed to queue profile snapshot refresh (session_key=%s)", session_key)

        save_session_analysis_sync(session_key, analysis_result)

        if classification is not None:
            save_session_topics_sync(session_key, classification)
            # Patterns from this session the synthesis left without a topic
            # take the session's primary one.
            try:
                from aiflow.core.database.user_model import backfill_pattern_topics
                backfill_pattern_topics(session)
            except Exception:
                logger.exception("Pattern topic backfill failed (session_key=%s)", session_key)

        # Session record is its own step. A failure here leaves the field
        # unchanged and the rest of session close still runs.
        try:
            from aiflow.workflow.session_record import save as save_session_record

            save_session_record(session, messages)
        except Exception:
            logger.exception("Session record failed (session_key=%s)", session_key)

        logger.info("Session analysis finished (session_key=%s)", session_key)

    finally:
        connections.close_all()


@shared_task
def record_last_session_mood(session_key: str):
    """Write last session mood for a session that never reaches close_session.

    Idle deactivation is that path. A stored end_mood_context skips the model call.
    """
    from aiflow.workflow.last_session_mood import save as save_last_session_mood

    try:
        try:
            session = UserSession.objects.get(session_key=session_key)
        except UserSession.DoesNotExist:
            logger.warning(
                "Session missing, last session mood skipped (session_key=%s)",
                session_key,
            )
            return
        _conversation, messages = fetch_history_sync(session_key)
        if not messages:
            logger.info("No history for last session mood (session_key=%s)", session_key)
            return
        save_last_session_mood(session, messages)
    except Exception:
        logger.exception("Last session mood failed (session_key=%s)", session_key)
    finally:
        connections.close_all()


@shared_task
def record_session_outcome(session_key: str):
    """Write emotional change and follow-up for a session that never reaches close_session.

    Idle deactivation is that path. A stored field skips that model call.
    A failure in one field leaves it unchanged and the other still runs.
    """
    from aiflow.workflow.session_outcome import save as save_session_outcome

    try:
        try:
            session = UserSession.objects.get(session_key=session_key)
        except UserSession.DoesNotExist:
            logger.warning(
                "Session missing, session outcome skipped (session_key=%s)",
                session_key,
            )
            return
        _conversation, messages = fetch_history_sync(session_key)
        if not messages:
            logger.info("No history for session outcome (session_key=%s)", session_key)
            return
        save_session_outcome(session, messages)
    except Exception:
        logger.exception("Session outcome failed (session_key=%s)", session_key)
    finally:
        connections.close_all()


def _session_tz(session):
    from aiflow.core.database.user_data import _session_timezone
    from aiflow.core.managers.smart_event import EventService

    tz = EventService._get_user_timezone(session.user, _session_timezone(session))
    return tz, str(tz)


def _local_label(value, tz):
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    return parsed.astimezone(tz).strftime("%Y-%m-%d %H:%M (%A)")


def _saved_events_for_review(session, tz):
    """Plans the extractor must not add again: this session's own events and
    the user's active plans from yesterday on."""
    from aiflow.core.managers.smart_event import _payload_text

    since = timezone.now() - timedelta(days=1)
    events = (
        SmartEvent.objects.filter(user_id=session.user_id)
        .filter(
            Q(session=session)
            | Q(status__in=[EventStatus.PENDING, EventStatus.EXPIRED], execute_at__gte=since)
        )
        .order_by("execute_at")[:50]
    )
    return [
        {
            "id": str(event.id),
            "text": _payload_text(event.payload),
            "local_time": _local_label(event.execute_at, tz),
            "status": event.status,
            "saved_in_this_conversation": event.session_id == session.pk,
        }
        for event in events
    ]


def extract_missed_smart_events(session, turns):
    """Session-close safety net: save the plans the user stated that the live
    agent did not save (for example, the session ended right after the agent
    asked for the hour). A plan with no hour lands at 09:00 on its day.
    Failures are logged; the rest of the analysis is unaffected."""
    from aiflow.core.database.user_data import add_extracted_smart_event
    from aiflow.workflow.agents.base.smart_event_extraction import SmartEventExtractor
    from aiflow.workflow.tools import user_data_tool

    if not user_data_tool.ENABLE_SMARTEVENT:
        return None

    try:
        tz, tz_name = _session_tz(session)
        conversation = "".join(
            f"[{_local_label(msg.get('created_at'), tz)}]\n"
            f"User: {msg.get('user_text') or ''}\nKAION: {msg.get('assistant_text') or ''}\n\n"
            for msg in turns
            if (msg.get("user_text") or "").strip()
        )
        if not conversation:
            return None

        found = SmartEventExtractor().extract(
            conversation,
            _saved_events_for_review(session, tz),
            timezone.now().astimezone(tz).isoformat(),
            tz_name,
        )
    except Exception:
        logger.exception("Smart event extraction failed (session_key=%s)", session.session_key)
        return None
    if not found:
        return []

    added = []
    for event in found:
        has_time = bool(event["time"])
        execute_at = f"{event['date']}T{event['time']}:00" if has_time else event["date"]
        try:
            result = add_extracted_smart_event(
                session.user_id,
                session,
                value=event["value"],
                execute_at=execute_at,
                time_given=has_time,
                event_type=event["event_type"],
                recurrence_key=event["recurrence_key"],
            )
        except Exception:
            logger.exception(
                "Saving an extracted smart event failed (session_key=%s)", session.session_key,
            )
            continue
        if result.get("success") and not result.get("duplicate"):
            added.append(result["key"])

    logger.info(
        "Smart event extraction at close (session_key=%s found=%s added=%s)",
        session.session_key, len(found), len(added),
    )
    return added


def synthesize_session(session, turns):
    """Session-end user-model update (Orchestration §13). Failures are
    logged; the rest of the analysis is already saved."""
    # Quotes KAION saved during the conversation get their turn (or go).
    try:
        from aiflow.core.database.user_model import bind_pending_evidence
        bind_pending_evidence(session, turns)
    except Exception:
        logger.exception("Binding in-session quotes failed (session_key=%s)", session.session_key)
    # Each turn carries its History id, so evidence can point back to it.
    conversation = "".join(
        f"[turn {msg.get('id')}] User: {msg.get('user_text') or ''}\nKAION: {msg.get('assistant_text') or ''}\n\n"
        for msg in turns
    )
    try:
        from aiflow.core.database.objective_signals import objective_summary
        from aiflow.core.database.user_model import taxonomy_for_synthesis
        from aiflow.core.external.profile_snapshot import refresh_snapshot
        # Fresh measured data for the links (this also refreshes the cache).
        snapshot = refresh_snapshot(session.user_id, session.session_key)
        synthesis = SessionSynthesis().synthesize(
            conversation,
            synthesis_context(session.user_id),
            timezone.now().date().isoformat(),
            objective_data=objective_summary(session.user_id, session, snapshot=snapshot),
            taxonomy=taxonomy_for_synthesis(),
        )
    except Exception:
        logger.exception("Session synthesis failed (session_key=%s)", session.session_key)
        return
    if synthesis is None:
        return

    try:
        counts = apply_session_synthesis(session.user_id, synthesis, session=session, turns=turns)
    except Exception:
        logger.exception("Applying session synthesis failed (session_key=%s)", session.session_key)
        counts = None

    try:
        UserSession.objects.filter(pk=session.pk).update(
            session_synthesis={**synthesis, "applied": counts},
        )
    except Exception:
        logger.exception("Saving session synthesis failed (session_key=%s)", session.session_key)
        return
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


@shared_task
def finalize_suspended_session(session_key: str):
    """Close out a session whose reconnect window passed without a reconnect:
    the summary and analyses that used to run at disconnect. Does nothing if
    the user reconnected or it was already closed out."""
    from asgiref.sync import async_to_sync

    from aiflow.core.database.sessions import claim_session_close_out
    from aiflow.core.managers.session import SessionManager

    try:
        ended_at = claim_session_close_out(session_key)
        if ended_at is None:
            logger.info("Suspended session needs no close-out (session_key=%s)", session_key)
            return
        async_to_sync(SessionManager.close_session)(session_key, ended_at=ended_at)
        logger.info("Suspended session closed out (session_key=%s)", session_key)
    except Exception:
        logger.exception("Suspended session close-out failed (session_key=%s)", session_key)
    finally:
        connections.close_all()


@shared_task
def record_session_record(session_key: str):
    """Write the session record for a session that never reaches close_session.

    Idle deactivation is that path. Stored labels for all three judgments
    skip the model call.
    """
    from aiflow.workflow.session_record import save as save_session_record

    try:
        try:
            session = UserSession.objects.get(session_key=session_key)
        except UserSession.DoesNotExist:
            logger.warning(
                "Session missing, session record skipped (session_key=%s)",
                session_key,
            )
            return
        _conversation, messages = fetch_history_sync(session_key)
        if not messages:
            logger.info("No history for session record (session_key=%s)", session_key)
            return
        save_session_record(session, messages)
    except Exception:
        logger.exception("Session record failed (session_key=%s)", session_key)
    finally:
        connections.close_all()
