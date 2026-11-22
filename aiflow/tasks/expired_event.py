import logging

from celery import shared_task
from django.utils import timezone

from aiflow.models import EventStatus, SmartEvent

logger = logging.getLogger(__name__)


@shared_task(name="aiflow.tasks.expired_event.expire_events")
def expire_events():
    now = timezone.now()

    due = SmartEvent.objects.filter(
        execute_at__lt=now,
    ).exclude(
        status__in=[
            EventStatus.COMPLETED,
            EventStatus.CANCELLED,
            EventStatus.EXPIRED,
        ]
    )
    ids = list(due.values_list("pk", flat=True))
    expired_count = SmartEvent.objects.filter(pk__in=ids).update(status=EventStatus.EXPIRED)

    # update() skips post_save, and the smart events API reads UserData.
    from aiflow.core.database.user_data import sync_smart_event

    for event in SmartEvent.objects.filter(pk__in=ids).select_related("session").iterator():
        try:
            sync_smart_event(event)
        except Exception:
            logger.exception("UserData sync failed for expired smart event %s", event.pk)

    logger.info("expire_events updated %s smart events to expired", expired_count)
    return expired_count
