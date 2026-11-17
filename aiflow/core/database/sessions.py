from django.utils import timezone
from channels.db import database_sync_to_async
from django.utils.timezone import now
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Max
from datetime import timedelta
import logging

from aiflow.models import UserSession, SessionStatus, History
from aiflow.text_limits import SESSION_SUMMARY_MAX_LENGTH, clip_stored_text

logger = logging.getLogger(__name__)
import os

AZURE_ENDPOINT = os.getenv("AZURE_ENDPOINT", "")
TRANSCRIPTION_MODEL = os.environ.get("TRANSCRIPTION_MODEL", "")
MODEL=os.getenv("MODEL", "")
GPT_MODEL = os.getenv("GPT_MODEL", "gpt-realtime-2")

from urllib.parse import urlparse, parse_qs

def extract_model_from_wss(wss_url: str) -> str | None:
    try:
        query_params = parse_qs(urlparse(wss_url).query)
        return query_params.get("model", [None])[0]
    except Exception:
        return None
    
@database_sync_to_async
def get_or_create_session(session_key: str, user_obj):
    db_session, created = UserSession.objects.get_or_create(
        user=user_obj,
        session_key=session_key,
        defaults={"status": SessionStatus.ACTIVE}
    )

    if created:
        db_session.created_at = timezone.now()
        db_session.last_interaction = timezone.now()
        db_session.save()

    return created, db_session

def end_user_session(session_key: str) -> str:
    try:
        session = UserSession.objects.get(session_key=session_key)
    except UserSession.DoesNotExist:
        return "Session not found."

    if session.status == "finished":
        return "This session is already closed."

    session.status = "finished"
    session.disactivate_at = now()
    session.expired_at = now()
    session.save()

    return True

@database_sync_to_async
def is_session_ready_for_analysis(session_key: str) -> bool:
    return UserSession.objects.filter(session_key=session_key,is_ready_for_analysis=True
    ).exists()

def fetch_history_sync(session_key: str):
    from aiflow.models import History, UserSession
    try:
        session_obj = UserSession.objects.get(session_key=session_key)
    except UserSession.DoesNotExist:
        return None, []

    mesaages_text = ""
    # Keep in sync with the fields read below — History.user_audio/assistant_audio
    # are multi-MB blobs that would otherwise be fetched and discarded.
    histories = (
        History.objects.filter(session=session_obj, is_harmful=False)
        .only(
            "id",
            "user_text",
            "assistant_text",
            "agent_name",
            "is_gettoknowyou",
            "user_audio_length",
            "created_at",
        )
        .order_by("created_at")
    )

    messages_list = [
        {
            "id": h.id,
            "user_text": h.user_text,
            "assistant_text": h.assistant_text,
            "agent_name": h.agent_name,
            "is_gettoknowyou": h.is_gettoknowyou,
            "user_audio_length": h.user_audio_length,
            "created_at": h.created_at.isoformat() if h.created_at else None
        }
        for h in histories
    ]

    for msg in messages_list[1:]:
        mesaages_text += f"User: {msg['user_text']}\nAssistant: {msg['assistant_text']}\n\n"

    return mesaages_text, messages_list


fetch_history = database_sync_to_async(fetch_history_sync)

@database_sync_to_async
def update_num_last_question(session_key: str, reset: bool = False) -> int:
    try:
        session = UserSession.objects.get(session_key=session_key)
        if reset:
            session.num_last_question = 0
        else:
            session.num_last_question = (session.num_last_question or 0) + 1

        session.save(update_fields=["num_last_question"])
        return session.num_last_question

    except UserSession.DoesNotExist as e:
        logger.warning(f"[update_num_last_question] Error: {e}")
        return 0
    
@database_sync_to_async
def get_num_last_question(session_key: str) -> int:
    from aiflow.models import UserSession

    try:
        session = UserSession.objects.get(session_key=session_key)
        return session.num_last_question or 0
    except UserSession.DoesNotExist:
        return 0
    
@database_sync_to_async
def get_last_user_summaries(user_id: int):
    from aiflow.models import UserSession, SessionStatus

    try:
        user_obj = User.objects.get(id=user_id)
    except User.DoesNotExist:
        return ["", "", ""]

    sessions = (
        UserSession.objects
        .filter(user=user_obj, status=SessionStatus.INACTIVE)
        .order_by("-created_at")[:3]
    )

    summaries = [s.session_summary or "" for s in sessions]

    while len(summaries) < 3:
        summaries.append("")

    return summaries

def get_last_welcome_messages(user_id: int):
    from aiflow.models import History, UserSession, SessionStatus

    try:
        user_obj = User.objects.get(id=user_id)
    except User.DoesNotExist:
        return ["", "", ""]

    sessions = (
        UserSession.objects
        .filter(user=user_obj, status=SessionStatus.INACTIVE)
        .order_by("-created_at")[:3]
    )

    welcome_messages = []

    for session in sessions:
        first_history = (
            History.objects
            .filter(session=session)
            .exclude(assistant_text__isnull=True)
            .exclude(assistant_text__exact="")
            .order_by("created_at")
            .first()
        )

        if first_history:
            welcome_messages.append(first_history.assistant_text)
        else:
            welcome_messages.append("")

    while len(welcome_messages) < 3:
        welcome_messages.append("")

    return welcome_messages

@database_sync_to_async
def get_initial_session_data(session_key: str, user_obj, user_id: int):
    from django.utils import timezone
    from aiflow.models import (
        UserSession,
        SessionStatus,
        UserEntityMemory,
        UserProfile,
        History,
    )

    now = timezone.now()
    result = {
        "session": None,
        "created": False,
        "summaries": ["", "", ""],
        "entities": {},
        "conversation_time": 0,
        "created_at": None,
        "previous_session_at": None,
        "mind_state": {
            "user_mind_state": None,
            "user_mind_evidence": None,
        },
        "current_session_history": [],
        "timezone": "UTC",
    }

    db_session, created = UserSession.objects.get_or_create(
        user=user_obj,
        session_key=session_key,
        defaults={
            "status": SessionStatus.ACTIVE,
            "created_at": now,
            "analysis_model": MODEL,
            "transcript_model": TRANSCRIPTION_MODEL,
            "realtime_model": (GPT_MODEL or extract_model_from_wss(AZURE_ENDPOINT) or "gpt-realtime-2"),
            "last_interaction": now,
        },
    )

    result["session"] = db_session
    result["created"] = created

    if db_session.created_at:
        result["created_at"] = db_session.created_at.isoformat()
        conversation_time = (now - db_session.created_at).total_seconds()
        result["conversation_time"] = max(0, int(conversation_time))

    if not created:
        histories = History.objects.filter(
            session=db_session, is_harmful=False
        ).order_by("created_at")

        result["current_session_history"] = [
            {
                "user_text": h.user_text,
                "assistant_text": h.assistant_text,
                "agent_name": h.agent_name,
                "created_at": h.created_at.isoformat() if h.created_at else None,
            }
            for h in histories
        ]

    previous_sessions = list(
        UserSession.objects.filter(
            user=user_obj,
            status=SessionStatus.INACTIVE,
        )
        .exclude(session_summary__isnull=True)
        .order_by("-created_at")[:3]
        .values_list("session_summary", "created_at")
    )
    result["summaries"] = (
        [summary for summary, _ in previous_sessions] + ["", "", ""]
    )[:3]
    if previous_sessions and previous_sessions[0][1]:
        result["previous_session_at"] = previous_sessions[0][1].isoformat()
    profile = (
        UserProfile.objects.only(
            "user_mind_state",
            "user_mind_evidence",
            "timezone",
        )
        .filter(user_id=user_id)
        .first()
    )

    if profile:
        result["mind_state"] = {
            "user_mind_state": profile.user_mind_state,
            "user_mind_evidence": profile.user_mind_evidence,
        }
        result["timezone"] = profile.timezone or "UTC"

    entity_obj = (
        UserEntityMemory.objects.only("entities")
        .filter(user_id=user_id)
        .first()
    )

    if entity_obj and entity_obj.entities:
        from aiflow.core.database.entitys import _consolidate_identity_name
        result["entities"] = _consolidate_identity_name(entity_obj.entities)

    welcome_data = get_last_welcome_messages(user_id)
    result["welcome_history"] = welcome_data
    print("======== get_initial_session_data ==========")
    print(result["current_session_history"])
    return result


def _clipped_session_summary(session_key, summary_text):
    clipped = clip_stored_text(summary_text, SESSION_SUMMARY_MAX_LENGTH)
    if (
        isinstance(summary_text, str)
        and len(summary_text) > SESSION_SUMMARY_MAX_LENGTH
    ):
        logger.warning(
            "session_summary truncated from %s to %s chars (session_key=%s)",
            len(summary_text),
            SESSION_SUMMARY_MAX_LENGTH,
            session_key,
        )
    return clipped


@database_sync_to_async
def close_session_db(session_key: str, summary_text: str | None, summary_anylsis: dict | None,
                     ended_at=None):
    """ended_at: when the user actually left. A suspended session is closed
    out RECONNECT_WINDOW_SECONDS later, and the wait must not count as part of
    its duration."""
    try:
        session = UserSession.objects.get(session_key=session_key)
    except UserSession.DoesNotExist:
        return

    now_time = ended_at or timezone.now()

    last_act = History.objects.filter(session=session).aggregate(
        last=Max("created_at")
    )["last"] or session.created_at

    duration = now_time - session.created_at
    real_duration = last_act - session.created_at

    session.disactivate_at = now_time
    session.duration = timedelta(seconds=round(duration.total_seconds(), 2))
    session.real_duration = timedelta(seconds=round(real_duration.total_seconds(), 2))
    session.status = SessionStatus.INACTIVE

    if summary_text:
        session.session_summary = _clipped_session_summary(session_key, summary_text)

    if summary_anylsis:
        session.session_analyze = summary_anylsis

    session.save(update_fields=[
        "disactivate_at",
        "duration",
        "real_duration",
        "status",
        "session_summary",
        "session_analyze"
    ])


FOLLOW_UP_HISTORY_SESSIONS = 50


def record_opening_decision(session_key, opening, *, new_user=False, decided_at=None) -> bool:
    """Keep this session's opening decision and its scores. The first decision
    stands: a reconnect never overwrites it. Never raises, because the session
    must start even if this cannot be saved."""
    decided_at = decided_at or timezone.now()
    try:
        with transaction.atomic():
            session = (
                UserSession.objects.select_for_update()
                .filter(session_key=session_key)
                .only("id", "session_metadata")
                .first()
            )
            if session is None:
                return False
            metadata = session.session_metadata if isinstance(session.session_metadata, dict) else {}
            if "opening_decision" in metadata:
                return False
            metadata["opening_decision"] = {
                **(opening or {}),
                "new_user": bool(new_user),
                "decided_at": decided_at.isoformat(),
            }
            session.session_metadata = metadata
            session.save(update_fields=["session_metadata"])
        return True
    except Exception:
        logger.exception("Could not save the opening decision (session_key=%s)", session_key)
        return False


def record_session_detail(session_key, key, value) -> bool:
    """Keep one detail of how this session was set up under
    session_metadata[key]. The first value stands: a reconnect never
    overwrites it. Never raises, because the session must start anyway."""
    try:
        with transaction.atomic():
            session = (
                UserSession.objects.select_for_update()
                .filter(session_key=session_key)
                .only("id", "session_metadata")
                .first()
            )
            if session is None:
                return False
            metadata = session.session_metadata if isinstance(session.session_metadata, dict) else {}
            if key in metadata:
                return False
            metadata[key] = value
            session.session_metadata = metadata
            session.save(update_fields=["session_metadata"])
        return True
    except Exception:
        logger.exception("Could not save session detail %s (session_key=%s)", key, session_key)
        return False


PROMPT_STARTS_KEPT = 10


def record_prompt_start(session_key, tries, *, event="connect", started_at=None) -> bool:
    """Keep which session-start tries ran and what the provider answered:
    each try's prompt version, whether data was trimmed, our token count, the
    provider's verdict and, when it refused, the count it reported. Appended
    under session_metadata["prompt_starts"] (last PROMPT_STARTS_KEPT kept).
    Never raises, because the session must start anyway."""
    started_at = started_at or timezone.now()
    try:
        with transaction.atomic():
            session = (
                UserSession.objects.select_for_update()
                .filter(session_key=session_key)
                .only("id", "session_metadata")
                .first()
            )
            if session is None:
                return False
            metadata = session.session_metadata if isinstance(session.session_metadata, dict) else {}
            starts = list(metadata.get("prompt_starts") or [])
            starts.append({"event": event, "started_at": started_at.isoformat(), "tries": list(tries)})
            metadata["prompt_starts"] = starts[-PROMPT_STARTS_KEPT:]
            session.session_metadata = metadata
            session.save(update_fields=["session_metadata"])
        return True
    except Exception:
        logger.exception("Could not save the prompt start (session_key=%s)", session_key)
        return False


PROMPT_REDUCTION_MAX_BUILDS = 10


def record_prompt_reduction(session_key, report, *, event="connect", mode=None, built_at=None) -> bool:
    """Keep what this session's prompt build cut to fit the token limit.

    Writes only when something was cut (or the build failed), so a prompt
    that fits costs no write. A session can build its prompt more than once
    (reconnects, provider rebuilds); each cut build is appended to "builds"
    (last PROMPT_REDUCTION_MAX_BUILDS kept) and the top-level totals cover
    all of them. Never raises, because the session must start anyway.
    """
    if not isinstance(report, dict) or not (report.get("reduced") or report.get("failed")):
        return False
    built_at = built_at or timezone.now()
    build = {
        **report,
        "event": event,
        "mode": mode,
        "built_at": built_at.isoformat(),
    }
    try:
        with transaction.atomic():
            session = (
                UserSession.objects.select_for_update()
                .filter(session_key=session_key)
                .only("id", "prompt_reduction")
                .first()
            )
            if session is None:
                return False
            current = session.prompt_reduction if isinstance(session.prompt_reduction, dict) else {}
            builds = [*(current.get("builds") or []), build][-PROMPT_REDUCTION_MAX_BUILDS:]

            removed_data = list(current.get("removed_data") or [])
            for field in report.get("removed_data") or []:
                if field not in removed_data:
                    removed_data.append(field)

            session.prompt_reduction = {
                "reduced": True,
                "failed": bool(current.get("failed")) or bool(report.get("failed")),
                "reduced_builds": int(current.get("reduced_builds") or 0) + 1,
                "token_limit": report.get("token_limit"),
                "max_initial_tokens": max(
                    int(current.get("max_initial_tokens") or 0), int(report.get("initial_tokens") or 0),
                ),
                "max_removed_tokens": max(
                    int(current.get("max_removed_tokens") or 0), int(report.get("removed_tokens") or 0),
                ),
                "removed_data": removed_data,
                "last_reduced_at": build["built_at"],
                "builds": builds,
            }
            session.save(update_fields=["prompt_reduction"])
        return True
    except Exception:
        logger.exception("Could not save the prompt reduction (session_key=%s)", session_key)
        return False


def recent_opening_decisions(user_id, *, exclude_session_key=None, limit=FOLLOW_UP_HISTORY_SESSIONS):
    """The opening decisions of the user's latest sessions, newest first.
    Returns [] on failure, so an opening can still be chosen."""
    try:
        sessions = UserSession.objects.filter(
            user_id=user_id, session_metadata__has_key="opening_decision",
        )
        if exclude_session_key:
            sessions = sessions.exclude(session_key=exclude_session_key)
        rows = sessions.order_by("-created_at").values_list("session_metadata", flat=True)[:limit]
        return [row["opening_decision"] for row in rows]
    except Exception:
        logger.exception("Could not load earlier opening decisions (user_id=%s)", user_id)
        return []


def save_session_analysis_sync(session_key: str, summary_analysis: dict | None):
    """Write only the analysis field — close_session_db recomputes duration from
    now(), so re-using it from a deferred worker would inflate every session."""
    if not summary_analysis:
        return

    UserSession.objects.filter(session_key=session_key).update(
        session_analyze=summary_analysis
    )


def get_user_summary_today(user):
    today = now().date()
    sessions = UserSession.objects.filter(
        user=user,
        disactivate_at__date=today,
        status__in=["finished", "disactive"]
    ).order_by("created_at")

    if not sessions.exists():
        return ""

    return "\n\n".join(
        s.session_summary.strip()
        for s in sessions
        if s.session_summary
    )

def deactivate_inactive_sessions(threshold_minutes):
    """Mark sessions whose last_interaction is older than the threshold
    as INACTIVE via a single bulk UPDATE per chunk. Returns their session keys.

    The previous implementation iterated the queryset and called .save()
    per row, which held a pool connection long enough that the cron
    started timing out behind the ASGI workers (Sentry CHAT-SERVICE-4).
    """
    threshold = timezone.now() - timedelta(minutes=threshold_minutes)
    inactive_sessions = list(
        UserSession.objects.filter(
            status=SessionStatus.ACTIVE,
            last_interaction__lt=threshold,
        )
    )
    if not inactive_sessions:
        return []

    for session in inactive_sessions:
        session.status = SessionStatus.INACTIVE
        session.disactivate_at = session.last_interaction
        session.idle_session = True
        delta_old = session.disactivate_at - session.created_at
        session.duration = timedelta(seconds=round(delta_old.total_seconds(), 2))

    UserSession.objects.bulk_update(
        inactive_sessions,
        fields=["status", "disactivate_at", "idle_session", "duration"],
        batch_size=500,
    )
    return [session.session_key for session in inactive_sessions]

@database_sync_to_async
def update_session_tokens( session_key, input_tokens, output_tokens, total_tokens):
    from aiflow.models import UserSession
    UserSession.objects.filter(session_key=session_key).update(
        tolal_tokens_input=input_tokens,
        tolal_tokens_output=output_tokens,
        tolal_tokens_count=total_tokens
    )

@database_sync_to_async
def update_session_analysis_flag(session_key: str):
    from aiflow.models import History, UserSession

    history_count = History.objects.filter(session__session_key=session_key
    ).count()

    is_ready = history_count >= 3
    UserSession.objects.filter(session_key=session_key
    ).update(is_ready_for_analysis=is_ready)

    return is_ready, history_count

@database_sync_to_async
def is_session_not_existing(session_key: str, user_id: int) -> bool:
    """
    Returns True ONLY if session does NOT exist.
    Returns False for any existing session (regardless of validity).
    """

    return not UserSession.objects.filter(
        session_key=session_key,
        user_id=user_id
    ).exists()

@database_sync_to_async
def get_latest_session_analysis(
    user_id: int,
    current_session_key: str | None = None,
) -> list[dict]:
    queryset = (
        UserSession.objects
        .filter(
            user_id=user_id,
            is_ready_for_analysis=True,
            session_analyze__isnull=False,
        )
        .exclude(session_analyze={})
    )

    if current_session_key:
        queryset = queryset.exclude(
            session_key=current_session_key
        )

    sessions = (
        queryset
        .order_by(
            "-last_interaction",
            "-created_at",
        )
        .values(
            "session_key",
            "session_analyze",
        )[:5]
    )

    results = []

    for session in sessions:
        analysis = session.get("session_analyze") or {}
        categories = analysis.get("categories") or {}

        # The validated, ID-based topics/subtopics (with parent_id linkage)
        # live under "categories" -- that's what aiflow.taxonomy.rules.validate()
        # produces. Top-level "topics"/"subtopics" are the flattened,
        # human-readable display fields (e.g. "subtopics": ["Generic work
        # talk"]) kept for legacy consumers, and top-level "topics" doesn't
        # exist at all in that shape. Fall back to the top-level fields only
        # for rows written by the raw/unvalidated analyzer path, which has
        # neither "categories" nor guaranteed dict entries.
        topics = categories.get("topics") or analysis.get("topics") or []
        subtopics = categories.get("subtopics") or analysis.get("subtopics") or []

        results.append({
            "session_key": session.get("session_key"),
            "topics": [
                {
                    "id": topic.get("id") if isinstance(topic, dict) else topic,
                    "primary": topic.get("primary", False) if isinstance(topic, dict) else False,
                }
                for topic in topics
                if (topic.get("id") if isinstance(topic, dict) else topic)
            ],
            "subtopics": [
                {
                    "id": subtopic.get("id") if isinstance(subtopic, dict) else subtopic,
                    "parent_id": subtopic.get("parent_id") if isinstance(subtopic, dict) else None,
                }
                for subtopic in subtopics
                if (subtopic.get("id") if isinstance(subtopic, dict) else subtopic)
            ],
        })

    return results

# --------------------------------------------------------------------------
# Reconnect window
#
# A disconnect no longer closes the session: it is suspended (status
# INACTIVE, expired_at = disconnect + RECONNECT_WINDOW_SECONDS) and the same
# session_id can connect again until expired_at. The close-out (summary,
# analyses) runs once the window has passed without a reconnect.
# session_metadata["reconnect"] records the suspend/resume/close-out times;
# its presence marks a session closed this way.
# --------------------------------------------------------------------------

RECONNECT_WINDOW_SECONDS = int(os.getenv("SESSION_RECONNECT_WINDOW_SECONDS", "600"))


def _reconnect_meta(session):
    metadata = session.session_metadata if isinstance(session.session_metadata, dict) else {}
    return metadata, dict(metadata.get("reconnect") or {})


@database_sync_to_async
def claim_session_for_connect(session_key: str, user_id, now=None) -> dict:
    """Whether an init may use this session_id, and if it is a resume,
    claim it (status back to ACTIVE) so a second connect cannot take it too.

    Returns {"state": ...}:
      "new"            no session with this id yet
      "resume"         a suspended session inside its window, now ACTIVE again;
                       also carries the token totals saved so far
      "already_active" another connection still holds it
      "expired"        closed, finished, or past its reconnect window
      "foreign"        the id belongs to another user
    """
    now = now or timezone.now()
    with transaction.atomic():
        session = (
            UserSession.objects.select_for_update()
            .filter(session_key=session_key)
            .first()
        )
        if session is None:
            return {"state": "new"}
        if str(session.user_id) != str(user_id):
            return {"state": "foreign"}
        if session.status == SessionStatus.ACTIVE:
            return {"state": "already_active"}

        metadata, reconnect = _reconnect_meta(session)
        if (
            session.status != SessionStatus.INACTIVE
            or not reconnect.get("suspended_at")
            or reconnect.get("closed_out_at")
            or not session.expired_at
            or session.expired_at <= now
        ):
            return {"state": "expired"}

        reconnect["resumes"] = int(reconnect.get("resumes") or 0) + 1
        reconnect["last_resumed_at"] = now.isoformat()
        metadata["reconnect"] = reconnect
        session.session_metadata = metadata
        session.status = SessionStatus.ACTIVE
        session.expired_at = None
        session.disactivate_at = None
        session.last_interaction = now
        session.save(update_fields=[
            "session_metadata", "status", "expired_at", "disactivate_at", "last_interaction",
        ])
        return {
            "state": "resume",
            "tokens": {
                "input": session.tolal_tokens_input or 0,
                "output": session.tolal_tokens_output or 0,
                "total": session.tolal_tokens_count or 0,
            },
        }


@database_sync_to_async
def suspend_session_db(session_key: str, window_seconds: int = None, now=None):
    """Disconnect without closing: the session can be resumed until the
    returned expired_at. Returns None when the session is not ACTIVE (ended
    with END SESSION, already closed or marked idle): the caller then closes it
    out right away, as before."""
    window_seconds = RECONNECT_WINDOW_SECONDS if window_seconds is None else window_seconds
    now = now or timezone.now()
    if window_seconds <= 0:
        return None
    with transaction.atomic():
        session = (
            UserSession.objects.select_for_update()
            .filter(session_key=session_key)
            .first()
        )
        if session is None or session.status != SessionStatus.ACTIVE:
            return None
        metadata, reconnect = _reconnect_meta(session)
        reconnect["suspended_at"] = now.isoformat()
        reconnect.pop("closed_out_at", None)
        metadata["reconnect"] = reconnect
        session.session_metadata = metadata
        session.status = SessionStatus.INACTIVE
        session.disactivate_at = now
        session.expired_at = now + timedelta(seconds=window_seconds)
        session.save(update_fields=["session_metadata", "status", "disactivate_at", "expired_at"])
        return session.expired_at


def claim_session_close_out(session_key: str, now=None):
    """Take the close-out of a suspended session whose window has passed.
    Returns when the user left (for the duration), or None when there is
    nothing to do: resumed, still inside the window, or already closed out.
    Safe to call more than once."""
    now = now or timezone.now()
    with transaction.atomic():
        session = (
            UserSession.objects.select_for_update()
            .filter(session_key=session_key)
            .first()
        )
        if session is None or session.status != SessionStatus.INACTIVE:
            return None
        metadata, reconnect = _reconnect_meta(session)
        if not reconnect.get("suspended_at") or reconnect.get("closed_out_at"):
            return None
        if session.expired_at and session.expired_at > now:
            return None
        reconnect["closed_out_at"] = now.isoformat()
        metadata["reconnect"] = reconnect
        session.session_metadata = metadata
        session.save(update_fields=["session_metadata"])
        return session.disactivate_at or now


def overdue_suspended_session_keys(now=None, limit=500):
    """Suspended sessions past their window that were never closed out (the
    scheduled close-out was lost, e.g. the broker was down)."""
    now = now or timezone.now()
    return list(
        UserSession.objects.filter(
            status=SessionStatus.INACTIVE,
            expired_at__lte=now,
            session_metadata__has_key="reconnect",
        )
        .exclude(session_metadata__reconnect__has_key="closed_out_at")
        .values_list("session_key", flat=True)[:limit]
    )
