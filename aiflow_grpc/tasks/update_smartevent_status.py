from celery import shared_task
from django.utils import timezone
from aiflow.models import SmartEvent, EventStatus


@shared_task
def expire_events():
    SmartEvent.objects.filter(
        execute_at__lt=timezone.now(),
    ).exclude(
        status__in=[
            EventStatus.COMPLETED,
            EventStatus.CANCELLED,
            EventStatus.EXPIRED
        ]
    ).update(status=EventStatus.EXPIRED)