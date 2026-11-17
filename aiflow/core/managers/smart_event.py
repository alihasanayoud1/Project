import re

from django.utils import timezone
from dateutil import parser
from aiflow.models import EvidenceStatus, SmartEvent, UserData, UserDataType, UserSession, EventStatus
from aiflow.text_limits import clip_stored_text
from django.contrib.auth import get_user_model
from datetime import date as dt_date, datetime, time as dt_time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from channels.db import database_sync_to_async

User = get_user_model()

# One clause, same cap as a topic outcome_note. Recurrence keys are short
# labels ("gym", "morning_run"), not sentences.
EVENT_OUTCOME_MAX = 500
RECURRENCE_KEY_MAX = 80
RECALL_LIMIT = 3

# Reminder levels, by how long is left when a session opens. Each level is
# raised at most once per event; a level skipped because the user was away is
# never replayed late, the one that matches the time left now is used.
REMINDER_2D_HOURS = 48
REMINDER_1D_HOURS = 24
# Two mentions of the same event stay at least this far apart.
REMINDER_GAP_HOURS = 12
# How far back an event that already passed (pending or expired) is loaded.
PAST_EVENT_DAYS = 7
CLOSED_EVENT_DAYS = 3

REMINDER_FLAGS = (
    "notified_before",
    "notified_after",
    "notified_2d",
    "notified_1d",
    "notified_requested",
)

# A plan with a day but no hour is set to this local hour on that day.
DEFAULT_EVENT_HOUR = 9
# Where a plan came from: the live conversation or the session-close review.
EVENT_ORIGIN_REALTIME = "realtime"
EVENT_ORIGIN_SESSION_CLOSE = "session_close"

_DATE_ONLY_RE = re.compile(r"^\s*(\d{4})-(\d{2})-(\d{2})\s*$")
_WORD_RE = re.compile(r"\w+", re.UNICODE)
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


def _plan_signature(text):
    """Case- and spacing-insensitive form of a plan's text, any script.

    Two adds of "Dentist  appointment" and "dentist appointment" (or the same
    Arabic phrase) on the same day are the same plan.
    """
    if not isinstance(text, str):
        return ""
    return " ".join(_WORD_RE.findall(text.casefold()))


def _parse_date_only(value):
    """date for a bare "YYYY-MM-DD" string, else None."""
    if not isinstance(value, str):
        return None
    match = _DATE_ONLY_RE.match(value)
    if not match:
        return None
    try:
        return dt_date(*(int(part) for part in match.groups()))
    except ValueError:
        return None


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
    def _get_user_timezone(user, tz_name=None):
        """The zone a local time is read in: tz_name (the session's client
        zone) when it is a valid IANA name, else the profile zone, else UTC."""
        if isinstance(tz_name, str) and tz_name.strip():
            try:
                return ZoneInfo(tz_name.strip())
            except (ZoneInfoNotFoundError, ValueError):
                pass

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
    def resolve_execute_at(value, user=None, *, tz_name=None, time_given=True, now=None):
        """Turn the time an agent sent into (utc_datetime, time_defaulted).

        A bare date ("2026-11-12"), or any value with time_given=False, means
        the user named a day but no hour: the plan is set to
        DEFAULT_EVENT_HOUR local time on that day. When that hour has already
        passed today, the next full hour today is used instead, so a plan for
        "today" is not lost. A time the user gave is used as is. Returns
        (None, False) for anything unparseable or not in the future.
        """
        now = now or timezone.now()
        user_tz = EventService._get_user_timezone(user, tz_name)

        day = _parse_date_only(value)
        if day is None:
            if isinstance(value, datetime):
                dt = value
            elif isinstance(value, str) and value.strip():
                try:
                    dt = parser.parse(value)
                except Exception:
                    return None, False
            else:
                return None, False

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=user_tz)

            if time_given:
                dt = dt.astimezone(dt_timezone.utc)
                return (dt, False) if dt > now else (None, False)

            day = dt.astimezone(user_tz).date()

        candidate = datetime.combine(day, dt_time(DEFAULT_EVENT_HOUR), tzinfo=user_tz)
        if candidate <= now:
            local_now = now.astimezone(user_tz)
            if day != local_now.date():
                return None, False
            next_hour = (local_now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
            if next_hour.date() != day:
                return None, False
            candidate = next_hour

        return candidate.astimezone(dt_timezone.utc), True

    @staticmethod
    def find_duplicate(user, payload_text, execute_at, recurrence_key=None, tz_name=None):
        """An active plan of the user on the same local day that is the same
        plan: same text, or same recurrence key. None when there is none."""
        user_obj = EventService._resolve_user(user)
        if user_obj is None or execute_at is None:
            return None

        signature = _plan_signature(payload_text)
        key = normalize_recurrence_key(recurrence_key)
        if not signature and not key:
            return None

        user_tz = EventService._get_user_timezone(user_obj, tz_name)
        local_day = execute_at.astimezone(user_tz).date()
        day_start = datetime.combine(local_day, dt_time.min, tzinfo=user_tz)
        day_end = day_start + timedelta(days=1)

        candidates = SmartEvent.objects.filter(
            user=user_obj,
            status=EventStatus.PENDING,
            execute_at__gte=day_start,
            execute_at__lt=day_end,
        ).order_by("created_at")

        for event in candidates:
            if signature and _plan_signature(_payload_text(event.payload)) == signature:
                return event
            if key and event.recurrence_key == key:
                return event
        return None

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
        *,
        tz_name=None,
        time_given=True,
        origin=EVENT_ORIGIN_REALTIME,
    ):
        """Create a pending plan, or return the same plan if it already exists.

        tz_name is the zone a time without an offset is read in (the session's
        client zone). time_given=False, or a bare date, sets the plan to
        DEFAULT_EVENT_HOUR on that day. A plan already pending on the same
        local day with the same text or recurrence key is returned instead of
        a second copy (event.deduplicated is True then); if that copy only had
        the default hour and a real hour is given now, it moves to that hour.
        """
        user_obj = EventService._resolve_user(user)

        if user_obj is None:
            return None

        session_obj = EventService._resolve_session(
            session
        )

        execute_at, time_defaulted = EventService.resolve_execute_at(
            execute_at,
            user=user_obj,
            tz_name=tz_name,
            time_given=time_given,
        )

        if execute_at is None:
            return None

        existing = EventService.find_duplicate(
            user_obj,
            _payload_text(payload),
            execute_at,
            recurrence_key=recurrence_key,
            tz_name=tz_name,
        )
        if existing is not None:
            metadata = existing.metadata or {}
            if not time_defaulted and metadata.get("time_defaulted"):
                existing.execute_at = execute_at
                metadata.pop("time_defaulted", None)
                for flag in REMINDER_FLAGS:
                    metadata.pop(flag, None)
                existing.metadata = metadata
                existing.save(update_fields=["execute_at", "metadata", "updated_at"])
            existing.deduplicated = True
            return existing

        metadata = {"origin": origin}
        if time_defaulted:
            metadata["time_defaulted"] = True
        if isinstance(tz_name, str) and tz_name.strip():
            metadata["timezone"] = tz_name.strip()

        event = SmartEvent.objects.create(
            user=user_obj,
            session=session_obj,
            event_type=event_type,
            payload=payload or {},
            execute_at=execute_at,
            status="pending",
            outcome=coerce_event_outcome(outcome),
            recurrence_key=normalize_recurrence_key(recurrence_key),
            metadata=metadata,
        )
        event.deduplicated = False

        return event

    @staticmethod
    def update_status(
        event_id,
        status=None,
        user_response=None,
        execute_at=None,
        payload=None,
        *,
        outcome=None,
        recurrence_key=None,
        remind_at=None,
        reminders=None,
        user=None,
    ):
        """Update one event.

        status=None keeps the stored status. remind_at is a time to mention the
        plan, not a new time for the plan; execute_at is the one that moves it.
        reminders="off" mutes reminders and keeps the plan, "on" lifts that.
        user, when given, limits the update to that user's own events.
        """
        try:
            lookup = {"id": event_id}
            if user is not None:
                lookup["user"] = EventService._resolve_user(user)
            event = SmartEvent.objects.select_related(
                "user"
            ).get(
                **lookup
            )

            update_fields = [
                "status",
                "metadata",
                "updated_at"
            ]

            metadata = {
                **(event.metadata or {}),
                "updated_at": timezone.now().isoformat()
            }
            if user_response is not None:
                metadata["user_response"] = user_response
            event.metadata = metadata

            moved = False
            if execute_at is not None:
                # A bare date moves the plan to the default hour that day.
                new_time, time_defaulted = EventService.resolve_execute_at(
                    execute_at,
                    user=event.user,
                    tz_name=metadata.get("timezone"),
                )

                if new_time is not None:
                    event.execute_at = new_time
                    moved = True

                    for flag in REMINDER_FLAGS:
                        event.metadata.pop(flag, None)

                    if time_defaulted:
                        event.metadata["time_defaulted"] = True
                    else:
                        event.metadata.pop("time_defaulted", None)

                    update_fields.append(
                        "execute_at"
                    )

            # An expired plan is only reopened by giving it a new future time.
            if status and not (
                status == EventStatus.PENDING
                and event.status == EventStatus.EXPIRED
                and not moved
            ):
                event.status = status

            if remind_at is not None:
                reminder_time = EventService._normalize_datetime(
                    remind_at,
                    user=event.user
                )
                if (
                    reminder_time is not None
                    and reminder_time > timezone.now()
                ):
                    event.metadata["remind_at"] = reminder_time.isoformat()
                    event.metadata.pop("notified_requested", None)

            if isinstance(reminders, str):
                setting = reminders.strip().lower()
                if setting == "off":
                    event.metadata["reminders_muted"] = True
                elif setting == "on":
                    event.metadata.pop("reminders_muted", None)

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

def _parse_iso(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = parser.isoparse(value)
    except Exception:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    return parsed


def _reminder_due(event, now, session_key=None):
    """Which reminder is due for a future event, or None.

    "requested" is a time the user asked to be reminded at. "2d" and "1d" are
    the automatic levels, picked from the time left. Muted events, events
    created in this very session, and events mentioned recently get none.
    """
    metadata = event.metadata or {}
    if metadata.get("reminders_muted"):
        return None

    remind_at = _parse_iso(metadata.get("remind_at"))
    if (
        remind_at is not None
        and remind_at <= now
        and not metadata.get("notified_requested")
    ):
        return "requested"

    if (
        session_key
        and event.session_id
        and getattr(event.session, "session_key", None) == session_key
    ):
        return None

    last = _parse_iso(metadata.get("last_surfaced_at"))
    if last is not None and now - last < timedelta(hours=REMINDER_GAP_HOURS):
        return None

    hours_left = (event.execute_at - now).total_seconds() / 3600
    if hours_left <= REMINDER_1D_HOURS:
        return None if metadata.get("notified_1d") else "1d"
    if hours_left <= REMINDER_2D_HOURS:
        # notified_before is the old single flag; it counts as this level.
        if metadata.get("notified_2d") or metadata.get("notified_before"):
            return None
        return "2d"
    return None


@database_sync_to_async
def get_pending_smart_events(
    user,
    mark_surfaced=True,
    session_key=None,
):
    now = timezone.now()

    window_start = now - timedelta(days=PAST_EVENT_DAYS)

    # The user's rejection lives on the user-model row; the event itself stays
    # pending, so it has to be left out here or it keeps coming back.
    rejected = list(
        UserData.objects.filter(
            user=user,
            data_type=UserDataType.SMART_EVENT,
            evidence_status=EvidenceStatus.REJECTED,
            is_active=True,
        ).values_list("key", flat=True)
    )

    # Expired rows stay in the list so a plan that passed unclosed is still
    # asked about once. The nightly job does not touch updated_at, so the
    # lookback is by execute_at.
    events = list(
        SmartEvent.objects.filter(
            user=user,
            status__in=[EventStatus.PENDING, EventStatus.EXPIRED],
            execute_at__gte=window_start,
        )
        .exclude(pk__in=rejected)
        .select_related("user", "session")
    )
    events.sort(
        key=lambda event: (
            event.priority,
            abs((event.execute_at - now).total_seconds()),
        )
    )

    def phase_of(event):
        if event.status == EventStatus.EXPIRED or event.execute_at <= now:
            return "after"

        return "before"

    reminders = {
        event.id: (
            _reminder_due(event, now, session_key)
            if phase_of(event) == "before"
            else None
        )
        for event in events
    }

    def is_surfaced(event):
        if phase_of(event) == "before":
            # Nothing due means nothing to raise yet.
            return reminders[event.id] is None

        return bool((event.metadata or {}).get("notified_after"))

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
                level = reminders[event.id]
                metadata[
                    "notified_requested" if level == "requested" else f"notified_{level}"
                ] = True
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
            "reminder": reminders.get(event.id),
            "reminders_muted": bool((event.metadata or {}).get("reminders_muted")),
            "time_defaulted": bool((event.metadata or {}).get("time_defaulted")),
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
        now - timedelta(days=CLOSED_EVENT_DAYS)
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
        .exclude(pk__in=rejected)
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
