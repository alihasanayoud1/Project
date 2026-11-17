from django.db.models import Sum
from aiflow.models import History
from asgiref.sync import sync_to_async

@sync_to_async
def get_session_user_audio_duration(session_id):
    total = History.objects.filter(
        session__session_key=session_id
    ).aggregate(total_seconds=Sum("user_audio_length"))["total_seconds"]

    return total or 0
