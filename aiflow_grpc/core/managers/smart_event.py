import re

from django.utils import timezone
from dateutil import parser
from aiflow.models import SmartEvent, UserSession, EventStatus
from aiflow.text_limits import clip_stored_text
from django.contrib.auth import get_user_model
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from channels.db import database_sync_to_async

User = get_user_model()

# One clause, same cap as a topic outcome_note. Recurrence keys are short
# labels ("gym", "morning_run"), not sentences.
EVENT_OUTCOME_MAX = 500
RECURRENCE_KEY_MAX = 80
RECALL_LIMIT = 3

_KEY_RE = re.compile(r"[^a-z0-9]+")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_KEY_STOP = {
    "the", "and", "for", "with", "that", "this", "again", "about",
    "last", "time", "was", "were", "have", "has", "had", "just",
    "event", "task", "plan",
}


def normalize_recurrence_key(value):
    """Stable label for a repeating plan. Empty or non-text becomes None.

    Stopwords drop out so "the gym again" and "gym" land on the same key.
    A label made only of stopwords keeps the raw cleaned text.
    """
    if not isinstance(value, str):
        return None
    tokens = [
        token
        for token in _TOKEN_RE.findall(value.strip().lower())
        if len(token) > 2 and token not in _KEY_STOP
    ]
    if tokens:
        # Strip a separator left by the cap so normalizing an already
        # normalized key returns the same label.
        return "_".join(tokens)[:RECURRENCE_KEY_MAX].strip("_")
    cleaned = _KEY_RE.sub("_", value.strip().lower()).strip("_")
    if not cleaned:
        return None
    return cleaned[:RECURRENCE_KEY_MAX]


def coerce_event_outcome(value):
    """One-line note of what followed. Empty or non-text becomes None."""
    if not isinstance(value, str):
        return None
    note = " ".join(value.split())
    if not note:
        return None
    return clip_stored_text(note, EVENT_OUTCOME_MAX)


def _payload_text(payload):
    if isinstance(payload, dict):
        raw = payload.get("raw")
        if isinstance(raw, str) and raw.strip():
            return raw
        parts = [
            str(item)
            for item in payload.values()
            if isinstance(item, (str, int)) and str(item).strip()
        ]
        return " ".join(parts)
    if isinstance(payload, str):
        return payload
    return ""


class EventService:

    @staticmethod
    def _resolve_user(user):
        if user is None:
            return None

        if isinstance(user, User):
            return user

        return User.objects.filter(id=user).first()

    @staticmethod
    def _resolve_session(session):
        if session is None:
            return None

        if isinstance(session, UserSession):
            return session

        return UserSession.objects.filter(
            session_key=session
        ).first()

    @staticmethod
    def _get_user_timezone(user):
        user_obj = EventService._resolve_user(user)

        if user_obj is None:
            return ZoneInfo("UTC")

        try:
            user_timezone = user_obj.profile.timezone
        except Exception:
            user_timezone = "UTC"

        if not user_timezone:
            user_timezone = "UTC"

        try:
            return ZoneInfo(user_timezone)
        except ZoneInfoNotFoundError:
            return ZoneInfo("UTC")

    @staticmethod
    def get_user_timezone_name(user):
        user_obj = EventService._resolve_user(user)

        if user_obj is None:
            return "UTC"

        try:
            user_timezone = user_obj.profile.timezone
        except Exception:
            user_timezone = None

        return user_timezone or "UTC"

    @staticmethod
    def _normalize_datetime(value, user=None):
        if value is None:
            return None

        if isinstance(value, datetime):
            dt = value

        elif isinstance(value, str):
            try:
                dt = parser.parse(value)
            except Exception:
                return None

        else:
            return None

        if dt.tzinfo is None:
            user_tz = EventService._get_user_timezone(user)

            dt = dt.replace(
                tzinfo=user_tz
            )

        return dt.astimezone(
            dt_timezone.utc
        )

    @staticmethod
    def get_user_local_datetime(value, user=None):
        if value is None:
            return None

        if isinstance(value, str):
            try:
                value = parser.parse(value)
            except Exception:
                return None

        if not isinstance(value, datetime):
            return None

        if value.tzinfo is None:
            value = timezone.make_aware(
                value,
                dt_timezone.utc
            )

        user_tz = EventService._get_user_timezone(user)

        return value.astimezone(
            user_tz
        )

    @staticmethod
    def emit(
        user,
        session=None,
        event_type=None,
        payload=None,
        execute_at=None,
        outcome=None,
        recurrence_key=None,
    ):
        user_obj = EventService._resolve_user(user)

        if user_obj is None:
            return None

        session_obj = EventService._resolve_session(
            session
        )

        execute_at = EventService._normalize_datetime(
            execute_at,
            user=user_obj
        )

        if execute_at is None:
            return None

        if execute_at <= timezone.now():
            return None

        event = SmartEvent.objects.create(
            user=user_obj,
            session=session_obj,
            event_type=event_type,
            payload=payload or {},
            execute_at=execute_at,
            status="pending",
            outcome=coerce_event_outcome(outcome),
            recurrence_key=normalize_recurrence_key(recurrence_key),
        )

        return event

    @staticmethod
    def update_status(event_id, status, user_response=None, execute_at=None, payload=None, *, outcome=None, recurrence_key=None):
        try:
            event = SmartEvent.objects.select_related(
                "user"
            ).get(
                id=event_id
            )

            update_fields = [
                "status",
                "metadata",
                "updated_at"
            ]

            event.status = status

            event.metadata = {
                **(event.metadata or {}),
                "user_response": user_response,
                "updated_at": timezone.now().isoformat()
            }

            if execute_at is not None:
                new_time = EventService._normalize_datetime(
                    execute_at,
                    user=event.user
                )

                if (
                    new_time is not None
                    and new_time > timezone.now()
                ):
                    event.execute_at = new_time

                    event.metadata.pop(
                        "notified_before",
                        None
                    )

                    event.metadata.pop(
                        "notified_after",
                        None
                    )

                    update_fields.append(
                        "execute_at"
                    )

            # Edit what the event is about. A blank payload must not wipe
            # a description that is already stored.
            if isinstance(payload, str) and payload.strip():
                event.payload = {"raw": payload.strip()}
                update_fields.append("payload")
            elif isinstance(payload, dict) and _payload_text(payload).strip():
                event.payload = payload
                update_fields.append("payload")

            # Keyword-only so the positional prefix (event_id, status,
            # user_response, execute_at, payload) cannot shift.
            note = coerce_event_outcome(outcome)
            if note:
                event.outcome = note
                update_fields.append("outcome")
            key = normalize_recurrence_key(recurrence_key)
            if key:
                event.recurrence_key = key
                update_fields.append("recurrence_key")

            event.save(update_fields=update_fields)

            return event

        except SmartEvent.DoesNotExist:
            return None

    @staticmethod
    def recall_related(user, recurrence_key, limit=RECALL_LIMIT):
        """Return events with an exact normalized recurrence key."""
        user_obj = EventService._resolve_user(user)
        key = normalize_recurrence_key(recurrence_key)
        if user_obj is None or key is None:
            return []

        result_limit = (
            RECALL_LIMIT
            if not isinstance(limit, int) or limit < 1
            else min(limit, RECALL_LIMIT)
        )
        events = SmartEvent.objects.filter(
            user=user_obj,
            recurrence_key=key,
        ).order_by("-execute_at", "-created_at")[:result_limit]

        return [
            {
                "id": str(event.id),
                "event_type": event.event_type,
                "status": event.status,
                "execute_at": event.execute_at.isoformat() if event.execute_at else None,
                "payload": _payload_text(event.payload),
                "outcome": event.outcome or None,
                "recurrence_key": event.recurrence_key or None,
            }
            for event in events
        ]

@database_sync_to_async
def get_pending_smart_events(
    user,
    mark_surfaced=True
):
    now = timezone.now()

    window_start = (
        now - timedelta(hours=24)
    )

    events = list(
        SmartEvent.objects.filter(
            user=user,
            status=EventStatus.PENDING,
            execute_at__gte=window_start,
        )
        .select_related("user")
        .order_by(
            "priority",
            "execute_at"
        )
    )

    def phase_of(event):
        if event.execute_at > now:
            return "before"

        return "after"

    def is_surfaced(event):
        metadata = event.metadata or {}

        if phase_of(event) == "before":
            return bool(
                metadata.get(
                    "notified_before"
                )
            )

        return bool(
            metadata.get(
                "notified_after"
            )
        )

    surfaced_before = {
        event.id: is_surfaced(event)
        for event in events
    }

    if mark_surfaced:
        for event in events:

            if surfaced_before[event.id]:
                continue

            metadata = event.metadata or {}

            if phase_of(event) == "before":
                metadata["notified_before"] = True
            else:
                metadata["notified_after"] = True

            metadata["last_surfaced_at"] = (
                now.isoformat()
            )

            event.metadata = metadata

            event.save(
                update_fields=[
                    "metadata",
                    "updated_at"
                ]
            )

            break

    def serialize(event, already_surfaced):
        local_execute_at = (
            EventService.get_user_local_datetime(
                event.execute_at,
                event.user
            )
        )

        user_timezone = (
            EventService.get_user_timezone_name(
                event.user
            )
        )

        return {
            "id": str(event.id),
            "event_type": event.event_type,
            "status": event.status,
            "execute_at": event.execute_at.isoformat() if event.execute_at else None,
            "local_execute_at": local_execute_at.isoformat() if local_execute_at else None,
            "user_timezone": user_timezone,
            "priority": event.priority,
            "payload": event.payload,
            "outcome": event.outcome or None,
            "recurrence_key": event.recurrence_key or None,
            "phase": phase_of(event),
            "already_surfaced": already_surfaced,
            "created_at": event.created_at.isoformat(),
            "updated_at": event.updated_at.isoformat(),
        }

    result = [
        serialize(
            event,
            surfaced_before[event.id]
        )
        for event in events
    ]

    recent_cutoff = (
        now - timedelta(days=3)
    )

    closed = (
        SmartEvent.objects
        .filter(
            user=user,
            status__in=[
                EventStatus.CANCELLED,
                EventStatus.COMPLETED
            ],
            updated_at__gte=recent_cutoff,
        )
        .select_related("user")
        .order_by("-updated_at")
    )

    result.extend(
        serialize(
            event,
            True
        )
        for event in closed
    )

    return result