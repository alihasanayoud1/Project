from celery import shared_task
from django.utils import timezone
from datetime import timedelta

from aiflow.models import SmartEvent
from aiflow.utils.smart_event_handler import EVENT_HANDLERS


@shared_task
def process_event(event_id):
    event = SmartEvent.objects.get(id=event_id)
    try:
        event.status = "processing"
        event.save()

        handler = EVENT_HANDLERS.get(event.event_type)

        if not handler:
            raise Exception(f"No handler for {event.event_type}")

        handler(event)

        event.status = "completed"
        event.save()

    except Exception as e:

        event.retry_count += 1
        event.last_error = str(e)

        if event.retry_count >= event.max_retries:
            event.status = "dead_letter"
        else:
            event.status = "retrying"
            event.execute_at = timezone.now() + timedelta(minutes=5)

        event.save()