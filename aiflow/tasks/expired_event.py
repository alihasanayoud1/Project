import logging

from celery import shared_task
from django.utils import timezone

from aiflow.models import EventStatus, SmartEvent

logger = logging.getLogger(__name__)


@shared_task(name="aiflow.tasks.expired_event.expire_events")
def expire_events():
    now = timezone.now()

    expired_count = SmartEvent.objects.filter(
        execute_at__lt=now,
    ).exclude(
        status__in=[
            EventStatus.COMPLETED,
            EventStatus.CANCELLED,
            EventStatus.EXPIRED,
        ]
    ).update(status=EventStatus.EXPIRED)

    logger.info("expire_events updated %s smart events to expired", expired_count)
    return expired_count
