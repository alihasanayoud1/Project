import logging
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone as dt_timezone

from celery import shared_task
from django.db import connections
from django.utils import timezone

from aiflow.core.database import create_log
from aiflow.core.external.backend import sync_talk_activity
from aiflow.models import UserSession

logger = logging.getLogger(__name__)

MIN_COUNTED_SESSION = timedelta(minutes=2)


def session_talk_time(session) -> timedelta:
    """Talk time for one session.

    A real_duration of 0 means the user connected but never spoke, so only a
    null falls through to duration. Sessions that never closed have neither
    value yet, so they use the last interaction.
    """
    if session.real_duration is not None:
        return session.real_duration
    if session.duration is not None:
        return session.duration
    if session.last_interaction is not None:
        return max(session.last_interaction - session.created_at, timedelta(0))
    return timedelta(0)


def build_talk_activity(day: date) -> list[dict]:
    """One payload per user with sessions created on the given UTC day."""
    start = datetime.combine(day, time.min, tzinfo=dt_timezone.utc)
    end = start + timedelta(days=1)
    sessions = UserSession.objects.filter(
        created_at__gte=start, created_at__lt=end,
    ).only("user_id", "created_at", "last_interaction", "duration", "real_duration")

    totals = defaultdict(lambda: {"talk": timedelta(0), "count": 0, "long": 0})
    for session in sessions:
        talk = session_talk_time(session)
        entry = totals[session.user_id]
        entry["talk"] += talk
        entry["count"] += 1
        if talk >= MIN_COUNTED_SESSION:
            entry["long"] += 1

    return [
        {
            "user_id": user_id,
            "date": day.isoformat(),
            "talk_minutes": round(entry["talk"].total_seconds() / 60, 2),
            "sessions_count": entry["count"],
            "sessions_at_least_2min_count": entry["long"],
            "source": "chat",
        }
        for user_id, entry in sorted(totals.items())
    ]


@shared_task
def sync_daily_talk_activity(day: str = None):
    """Send the previous UTC day's talk activity to the backend, one call per
    user. Pass an ISO date to rerun a specific day."""
    try:
        target = date.fromisoformat(day) if day else timezone.now().date() - timedelta(days=1)
        payloads = build_talk_activity(target)
        sent = sum(1 for payload in payloads if sync_talk_activity(payload))

        logger.info(
            "Talk activity sync finished (date=%s users=%s sent=%s)",
            target, len(payloads), sent,
        )
        create_log(
            session_key=None,
            input_data={"date": target.isoformat()},
            output_data={"users": len(payloads), "sent": sent},
            log_type="CRON",
            name="Talk Activity Sync",
        )
    except Exception as exc:
        logger.exception("Talk activity sync failed (day=%s)", day)
        create_log(
            session_key=None,
            input_data={"date": day},
            output_data={"error": str(exc)},
            log_type="CRON_ERROR",
            name="Talk Activity Sync Failed",
        )
    finally:
        connections.close_all()
