"""Objective data the session-end synthesis can link to what the user said
(Orchestration §13: objective-signal links).

Only what the system measures itself, never what the user said: the latest
KPI / NPS snapshot, games played, app usage and this session's emotion
snapshots, plus the profile snapshot from the profiling service and the
backend (core/external/profile_snapshot.py): questionnaire facets, wearable
sleep and steps against the user's baseline (with consent), app events,
behaviour variables and agent trends.
"""

import logging
from collections import Counter
from datetime import timedelta

from django.db.models import Avg
from django.utils import timezone

from aiflow.core.database.kpi import format_kpi_nps
from aiflow.core.managers.measured_profile import objective_lines
from aiflow.models import Emotion, KpiResult, Log, UserSession

logger = logging.getLogger(__name__)

WINDOW_DAYS = 14
MAX_GAME_NAMES = 5


def _kpi_lines(user_id):
    results = list(KpiResult.objects.filter(user_id=user_id).order_by("-calculation_date")[:2])
    if not results:
        return []
    block = format_kpi_nps(results[0], results[1] if len(results) > 1 else None)
    return [f"KPI / NPS (calculated {results[0].calculation_date}):"] + [f"  {line}" for line in block.splitlines()]


def _game_name(value):
    if isinstance(value, dict):
        for key in ("game_name", "title", "name"):
            if value.get(key):
                return str(value[key])[:60]
    return ""


def _games_line(user_id, since):
    logs = Log.objects.filter(
        log_type="Game", name="submit_game", session__user_id=user_id, created_at__gte=since,
    ).order_by("-created_at")
    count = logs.count()
    if not count:
        return f"Games played in the last {WINDOW_DAYS} days: none."
    names = [name for name in (_game_name(log.value) for log in logs[:20]) if name]
    common = ", ".join(name for name, _ in Counter(names).most_common(MAX_GAME_NAMES))
    return f"Games played in the last {WINDOW_DAYS} days: {count}" + (f" ({common})." if common else ".")


def _usage_line(user_id, since, exclude_session=None):
    sessions = UserSession.objects.filter(user_id=user_id, created_at__gte=since)
    if exclude_session is not None:
        sessions = sessions.exclude(pk=exclude_session.pk)
    count = sessions.count()
    if not count:
        return f"Other KAION sessions in the last {WINDOW_DAYS} days: none."
    avg = sessions.exclude(duration__isnull=True).aggregate(avg=Avg("duration"))["avg"]
    minutes = f", about {round(avg.total_seconds() / 60)} min each" if avg else ""
    return f"Other KAION sessions in the last {WINDOW_DAYS} days: {count}{minutes}."


def _emotion_line(session):
    if session is None:
        return ""
    counts = Counter(Emotion.objects.filter(session=session).values_list("emotion_class", flat=True))
    if not counts:
        return ""
    parts = ", ".join(f"{label} {counts[label]}" for label in ("negative", "neutral", "positive") if counts[label])
    return f"Emotion snapshots during this session: {parts}."


def objective_summary(user_id, session=None, now=None, snapshot=None) -> str:
    """A short text block of measured data for the synthesis, or "" when there
    is none. Never raises."""
    now = now or timezone.now()
    since = now - timedelta(days=WINDOW_DAYS)
    lines = []
    for part in (
        lambda: _kpi_lines(user_id),
        lambda: [_games_line(user_id, since)],
        lambda: [_usage_line(user_id, since, exclude_session=session)],
        lambda: [_emotion_line(session)],
        lambda: objective_lines(snapshot),
    ):
        try:
            lines.extend(line for line in part() if line)
        except Exception:
            logger.exception("Objective summary part failed (user_id=%s)", user_id)
    return "\n".join(lines)
