"""Keeps each user's profile snapshot (profiling service + backend) fresh, so
a session start can read it from Redis without calling the APIs."""

import logging
from datetime import timedelta

from celery import shared_task
from django.db import connections
from django.utils import timezone

from aiflow.core.external.profile_snapshot import refresh_snapshot

logger = logging.getLogger(__name__)

ACTIVE_WITHIN_DAYS = 14
# After a session the backend recalculates KPIs; refresh again once it is done.
AFTER_SESSION_DELAY_SECONDS = 300


@shared_task
def refresh_profile_snapshot(user_id: int, session_key: str = "*"):
    try:
        refresh_snapshot(user_id, session_key or "*")
    finally:
        connections.close_all()


@shared_task
def refresh_recent_profile_snapshots():
    """Queue refreshes for users with sessions in the last ACTIVE_WITHIN_DAYS."""
    from aiflow.models import UserSession

    try:
        since = timezone.now() - timedelta(days=ACTIVE_WITHIN_DAYS)
        user_ids = (
            UserSession.objects.filter(created_at__gte=since)
            .values_list("user_id", flat=True)
            .distinct()
        )
        count = 0
        for user_id in user_ids:
            refresh_profile_snapshot.delay(user_id)
            count += 1
        logger.info("Queued %s profile snapshot refreshes", count)
    finally:
        connections.close_all()
