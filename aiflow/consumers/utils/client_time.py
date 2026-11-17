"""Client-reported local time from the init payload ."""
from zoneinfo import ZoneInfo

from channels.db import database_sync_to_async


def build_client_time_context(data):
    """Client-reported local time from a validated init payload, or None."""
    if not (data.get("client_utc") and data.get("timezone")):
        return None
    user_timezone = ZoneInfo(data["timezone"])
    return {
        "local_datetime": data.get("client_time")
        or data["client_utc"].astimezone(user_timezone).isoformat(),
        "utc_datetime": data["client_utc"].isoformat(),
        "utc_offset_minutes": data.get("utc_offset_minutes"),
        "timezone": data["timezone"],
    }


@database_sync_to_async
def save_client_time_context(session_key, time_context):
    from aiflow.models import UserSession

    updated = UserSession.objects.filter(session_key=session_key).update(
        client_time_context=time_context
    )
    if updated != 1:
        raise RuntimeError(
            f"Could not save client time context for session {session_key}"
        )
