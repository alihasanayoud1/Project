import logging

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max, Sum
from django.utils import timezone

from aiflow.core.managers.files import upload_voice
from aiflow.models import Answer, Guardrail, History, Log, TopicCategory, UserSession
from aiflow.utils.embeddings import get_embedding_async

logger = logging.getLogger(__name__)
User = get_user_model()

_VALID_TOPICS = {c.value for c in TopicCategory}

def _coerce_topic_category(raw):
    if isinstance(raw, str) and raw in _VALID_TOPICS:
        return raw
    return None

def _strip_nul_bytes(value):
    """Recursively drop NUL bytes from strings.

    Postgres text/json columns reject \\x00 outright (DataError: "unsupported
    Unicode escape sequence"). Text feeding these fields can carry a stray NUL
    (seen so far in a guardrail rule string), which otherwise aborts the
    Log/History insert for the whole turn. Stripping is always safe here --
    NUL is never meaningful content in these text/JSON fields.
    """
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        return {key: _strip_nul_bytes(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_strip_nul_bytes(item) for item in value]
    return value

@database_sync_to_async
def _write_history(
    user_id,
    session_key,
    question,
    answer,
    user_audio_path,
    assistant_audio_path,
    embedding_vector,
    user_audio_length,
    action,
    recommendation_result,
    harmful_result,
    interrupted,
    topic_category,
    message_is_harmful,
    answer_obj=None,
    guardrail_obj=None,
    agent_name=None,
    start_gettoknowyou=False,
    finish_gettoknowyou=False,
    is_gettoknowyou=False,
    user_item_ids=None,
    transcript_status=None,
):
    try:
        user_obj = User.objects.get(id=user_id)
    except User.DoesNotExist:
        logger.warning(
            "[_write_history] User not found: %s",
            user_id,
        )
        return None

    try:
        session_obj = UserSession.objects.get(
            session_key=session_key
        )
    except UserSession.DoesNotExist:
        logger.warning(
            "[_write_history] Session not found: %s",
            session_key,
        )
        return None

    history = History.objects.create(
        user=user_obj,
        session=session_obj,
        answer=answer_obj,
        guardrail=guardrail_obj,
        embedding=embedding_vector,
        user_text=_strip_nul_bytes(question),
        assistant_text=_strip_nul_bytes(answer),
        user_audio_url=user_audio_path,
        assistant_audio_url=assistant_audio_path,
        user_audio_length=user_audio_length,
        recommendation_result=_strip_nul_bytes(recommendation_result),
        agent_name=agent_name,
        topic_category=_coerce_topic_category(topic_category),
        is_harmful=message_is_harmful,
        created_at=timezone.now(),
        start_gettoknowyou=bool(start_gettoknowyou),
        finish_gettoknowyou=bool(finish_gettoknowyou),
        is_gettoknowyou=bool(is_gettoknowyou),
        user_item_ids=user_item_ids,
        transcript_status=transcript_status,
    )

    if harmful_result:
        Log.objects.create(
            history=history,
            session=session_obj,
            log_type="Internal Tool",
            name="Harmful Tool",
            value=_strip_nul_bytes(harmful_result),
        )

    if interrupted:
        Log.objects.create(
            history=history,
            session=session_obj,
            log_type="System",
            name="interrupted",
            value={
                "interrupted": interrupted,
            },
        )

    logger.info(
        "[_write_history] Created History ID=%s session=%s start=%s finish=%s is_gettoknowyou=%s answer_id=%s",
        history.id,
        session_key,
        start_gettoknowyou,
        finish_gettoknowyou,
        is_gettoknowyou,
        answer_obj.id if answer_obj else None,
    )

    return history.id


async def save_message(
    user_id,
    session_key,
    question,
    answer,
    user_audio,
    assistant_audio,
    user_audio_length,
    action,
    recommendation_result,
    harmful_result,
    interrupted,
    topic_category=None,
    message_is_harmful=False,
    answer_id=None,
    guardrail_id=None,
    agent_name=None,
    start_gettoknowyou=False,
    finish_gettoknowyou=False,
    
    gettoknowyou_start_history_id=None,
    user_item_ids=None,
    transcript_status=None,
):
    guardrail_obj = None

    logger.info(
        "[save_message] session=%s start=%s finish=%s answer_id=%s gtky_start_id=%s",
        session_key,
        start_gettoknowyou,
        finish_gettoknowyou,
        answer_id,
        gettoknowyou_start_history_id,
    )

    if guardrail_id:
        guardrail_obj = await sync_to_async(
            Guardrail.objects.filter(
                guardrail_id=guardrail_id
            ).first
        )()


    current_is_gettoknowyou = bool(
        start_gettoknowyou
        or finish_gettoknowyou
        or gettoknowyou_start_history_id
    )

    if current_is_gettoknowyou and not answer_id and gettoknowyou_start_history_id:
        flow_active = await is_gettoknowyou_active(session_key)

        logger.info(
            "[save_message] GTKY flow check session=%s start_history_id=%s active=%s start=%s finish=%s",
            session_key,
            gettoknowyou_start_history_id,
            flow_active,
            start_gettoknowyou,
            finish_gettoknowyou,
        )

        if flow_active or finish_gettoknowyou:
            start_row = await sync_to_async(
                History.objects.filter(
                    id=gettoknowyou_start_history_id
                ).only("id", "answer_id").first
            )()

            if start_row and start_row.answer_id:
                answer_id = start_row.answer_id

                logger.info(
                    "[save_message] Inherited answer_id=%s from start_history_id=%s session=%s",
                    answer_id,
                    gettoknowyou_start_history_id,
                    session_key,
                )
        else:
            logger.info(
                "[save_message] GTKY already finished, NOT inheriting answer_id "
                "from start_history_id=%s session=%s",
                gettoknowyou_start_history_id,
                session_key,
            )

    answer_obj = None

    if answer_id:
        answer_obj = await sync_to_async(
            Answer.objects.filter(
                id=answer_id
            ).first
        )()

        if not answer_obj:
            logger.warning(
                "[save_message] answer_id=%s provided but no matching Answer row found "
                "(session=%s) -- history will be saved without an answer link",
                answer_id,
                session_key,
            )

    message_id = (
        f"msg-{int(timezone.now().timestamp() * 1000)}"
    )

    upload = sync_to_async(upload_voice)

    user_audio_path = None
    assistant_audio_path = None

    if user_audio:
        try:
            result = await upload(
                user_id=user_id,
                session_id=session_key,
                message_id=message_id,
                role="user",
                file_bytes=user_audio,
            )

            user_audio_path = result.get(
                "blob_name"
            )

        except Exception as e:
            logger.warning(
                "[save_message] User audio upload failed: %s",
                e,
            )

    if assistant_audio:
        try:
            result = await upload(
                user_id=user_id,
                session_id=session_key,
                message_id=message_id,
                role="bot",
                file_bytes=assistant_audio,
            )

            assistant_audio_path = result.get(
                "blob_name"
            )

        except Exception as e:
            logger.warning(
                "[save_message] Assistant audio upload failed: %s",
                e,
            )

    embedding_vector = await get_embedding_async(f"{question} {answer}")

    # User facts are no longer extracted from every message; the agent adds
    # them itself with the add_user_data tool.
    history_id = await _write_history(
        user_id=user_id,
        session_key=session_key,
        question=question,
        answer=answer,
        user_audio_path=user_audio_path,
        assistant_audio_path=assistant_audio_path,
        embedding_vector=embedding_vector,
        user_audio_length=user_audio_length,
        action=action,
        recommendation_result=recommendation_result,
        harmful_result=harmful_result,
        interrupted=interrupted,
        topic_category=topic_category,
        message_is_harmful=message_is_harmful,
        answer_obj=answer_obj,
        guardrail_obj=guardrail_obj,
        agent_name=agent_name,
        start_gettoknowyou=start_gettoknowyou,
        finish_gettoknowyou=finish_gettoknowyou,
        is_gettoknowyou=False,
        user_item_ids=user_item_ids,
        transcript_status=transcript_status,
    )

    if not history_id:
        return None

    if finish_gettoknowyou:
      
        anchor_start_id = gettoknowyou_start_history_id or history_id

        if not gettoknowyou_start_history_id:
            logger.warning(
                "[save_message] finish_gettoknowyou without gettoknowyou_start_history_id "
                "(start and finish in the same turn?) session=%s history=%s",
                session_key,
                history_id,
            )

        result = await complete_gettoknowyou(
            anchor_start_id,
            history_id,
            session_key=session_key,
        )

        logger.info(
            "[save_message] Submit processed session=%s history=%s result=%s",
            session_key,
            history_id,
            result,
        )

    return history_id


# Rows whose user_text still waits for a transcript (or a re-transcription).
UNRESOLVED_TRANSCRIPT_STATUSES = ("pending", "failed")
# Set by the offline re-transcription when it gave up for good. Terminal: not unresolved,
# so later closes do not wait for it. Column is a free CharField(max_length=16), no migration.
TRANSCRIPT_UNRECOVERABLE = "unrecoverable"
# Status of a complete provider transcript (events.compute_turn_transcript returns it as "provider").
TRANSCRIPT_PROVIDER_FINAL = "provider"
# Only a final provider transcript may replace an offline or unrecoverable row. Partial
# ("pending") and blank ("empty") provider results never overwrite those rows.
PROVIDER_REPLACEABLE_TRANSCRIPT_STATUSES = UNRESOLVED_TRANSCRIPT_STATUSES + ("offline", TRANSCRIPT_UNRECOVERABLE)

# user_text values that carry no user speech; entity extraction is skipped for them.
_NO_EXTRACT_TEXTS = frozenset({"", "start_converation"})

ENTITY_REEXTRACT_REQUESTED_LOG = "entity_reextract_requested"
ENTITY_REEXTRACT_DONE_LOG = "entity_reextract_done"


def _sync_user_chat_message(history_id: int, text: str) -> None:
    """Keep ChatMessage USER row in sync when a late or offline transcript updates History."""
    from aiflow.core.database.messages import _clean
    from aiflow.models import ChatMessage, ChatMessageType

    cleaned = _clean(text or "")
    updated_msgs = ChatMessage.objects.filter(
        history_id=history_id,
        message_type=ChatMessageType.USER,
    ).update(content=cleaned)
    if updated_msgs or not cleaned.strip():
        return
    history = History.objects.filter(id=history_id).only("id", "session_id", "user_id", "created_at").first()
    if history is None or history.session_id is None:
        return
    first_step = (
        ChatMessage.objects.filter(history_id=history_id)
        .order_by("position", "id")
        .only("turn_id", "created_at")
        .first()
    )
    ChatMessage.objects.create(
        session_id=history.session_id,
        user_id=history.user_id,
        history_id=history.id,
        turn_id=first_step.turn_id if first_step else None,
        position=0,
        message_type=ChatMessageType.USER,
        content=cleaned,
        created_at=first_step.created_at if first_step else history.created_at,
    )


def update_history_transcript(history_id, user_text, transcript_status, *, from_provider: bool = False) -> int:
    """Write the user transcript and its status, only while the row is unresolved.

    Also updates or inserts the corresponding USER ChatMessage row so the API
    serializer (which reads ChatMessage first) returns the recovered transcript.
    """
    text = _strip_nul_bytes(user_text or "")
    if from_provider and transcript_status == TRANSCRIPT_PROVIDER_FINAL:
        statuses = PROVIDER_REPLACEABLE_TRANSCRIPT_STATUSES
    else:
        statuses = UNRESOLVED_TRANSCRIPT_STATUSES
    with transaction.atomic():
        updated = History.objects.filter(
            id=history_id,
            transcript_status__in=statuses,
        ).update(
            user_text=text,
            transcript_status=transcript_status,
        )
        if updated:
            _sync_user_chat_message(history_id, text)
    return updated


def mark_history_transcript_failed(history_id) -> int:
    """Set transcript_status to failed, only while the row is unresolved."""
    return History.objects.filter(
        id=history_id,
        transcript_status__in=UNRESOLVED_TRANSCRIPT_STATUSES,
    ).update(transcript_status="failed")


def mark_history_transcript_unrecoverable(history_id) -> int:
    """Set transcript_status to unrecoverable, only while the row is unresolved."""
    return History.objects.filter(
        id=history_id,
        transcript_status__in=UNRESOLVED_TRANSCRIPT_STATUSES,
    ).update(transcript_status=TRANSCRIPT_UNRECOVERABLE)


def count_unresolved_transcripts(session_key: str) -> int:
    """Unresolved rows of a session that have audio to re-transcribe."""
    return History.objects.filter(
        session__session_key=session_key,
        transcript_status__in=UNRESOLVED_TRANSCRIPT_STATUSES,
        user_audio_url__isnull=False,
    ).count()


@database_sync_to_async
def mark_history_interrupted(history_id):
    """Flag an already-saved turn as interrupted (the user stopped playback
    after the turn was finalized). Idempotent: one "interrupted" Log per row."""
    history = History.objects.filter(id=history_id).only("id", "session_id").first()
    if not history:
        logger.warning("[mark_history_interrupted] History not found: %s", history_id)
        return False

    _, created = Log.objects.get_or_create(
        history=history,
        log_type="System",
        name="interrupted",
        defaults={
            "session_id": history.session_id,
            "value": {"interrupted": True},
        },
    )
    return created


@database_sync_to_async
def get_gettoknowyou_answer_id(session_key: str):
    start = (
        History.objects.filter(
            session__session_key=session_key,
            start_gettoknowyou=True,
            is_gettoknowyou=False,
        )
        .order_by("-id")
        .first()
    )

    if not start:
        return None

    if start.answer_id:
        return start.answer_id

    answer_id = (
        History.objects.filter(
            session__session_key=session_key,
            id__gte=start.id,
            is_gettoknowyou=False,
            answer_id__isnull=False,
        )
        .order_by("id")
        .values_list(
            "answer_id",
            flat=True,
        )
        .first()
    )

    return answer_id


@database_sync_to_async
def is_gettoknowyou_active(session_key: str):
    start = (
        History.objects.filter(
            session__session_key=session_key,
            start_gettoknowyou=True,
            is_gettoknowyou=False,
        )
        .order_by("-id")
        .first()
    )

    if not start:
        return False

    finish_exists = History.objects.filter(
        session__session_key=session_key,
        finish_gettoknowyou=True,
        id__gt=start.id,
        is_gettoknowyou=False,
    ).exists()

    return not finish_exists


@database_sync_to_async
def get_active_gettoknowyou(session_key: str):
    start = (
        History.objects.filter(
            session__session_key=session_key,
            start_gettoknowyou=True,
            is_gettoknowyou=False,
        )
        .order_by("-id")
        .first()
    )

    if not start:
        return None

    finish_exists = History.objects.filter(
        session__session_key=session_key,
        finish_gettoknowyou=True,
        id__gt=start.id,
        is_gettoknowyou=False,
    ).exists()

    if finish_exists:
        return None

    return {
        "history_id": start.id,
        "session_key": session_key,
        "answer_id": start.answer_id,
    }


async def start_gettoknowyou(session_key: str):
    active_flow = await get_active_gettoknowyou(
        session_key
    )

    if active_flow:
        return {
            "started": False,
            "reason": "active_flow_exists",
            "history_id": active_flow["history_id"],
            "answer_id": active_flow.get("answer_id"),
        }

    return {
        "started": True,
        "history_id": None,
        "answer_id": None,
    }

@database_sync_to_async
def mark_gettoknowyou_history(start_history_id: int, finish_history_id: int, session_key: str = None):
    if not start_history_id or not finish_history_id:
        logger.warning(
            "[mark_gettoknowyou_history] Missing ids start=%s finish=%s",
            start_history_id,
            finish_history_id,
        )

        return {
            "success": False,
            "reason": "missing_ids",
            "updated_count": 0,
        }

    if start_history_id > finish_history_id:
        logger.warning(
            "[mark_gettoknowyou_history] start_history_id > finish_history_id "
            "(start=%s finish=%s)",
            start_history_id,
            finish_history_id,
        )
        start_history_id, finish_history_id = finish_history_id, start_history_id

    with transaction.atomic():
        finish_qs = (
            History.objects.select_for_update()
            .filter(id=finish_history_id)
        )
        if session_key:
            finish_qs = finish_qs.filter(session__session_key=session_key)

        finish_row = finish_qs.only("id", "answer_id").first()

        if not finish_row:
            logger.warning(
                "[mark_gettoknowyou_history] Finish history not found: %s (session_key=%s)",
                finish_history_id,
                session_key,
            )
            return {
                "success": False,
                "reason": "finish_not_found",
                "updated_count": 0,
            }

        update_fields = {"is_gettoknowyou": True}

        if finish_row.answer_id:
            update_fields["answer_id"] = finish_row.answer_id
        else:
            logger.warning(
                "[mark_gettoknowyou_history] Finish history %s has no answer_id to propagate",
                finish_history_id,
            )

        range_qs = History.objects.select_for_update().filter(
            id__gte=start_history_id,
            id__lte=finish_history_id,
            is_gettoknowyou=False,
        )
        if session_key:
            # Critical: History.id is a global auto-increment shared across all
            # users/sessions. Without this filter, concurrent sessions whose
            # row ids happen to fall inside this id range would incorrectly
            # get their answer_id / is_gettoknowyou overwritten too.
            range_qs = range_qs.filter(session__session_key=session_key)

        updated_count = range_qs.update(**update_fields)

        logger.info(
            "[mark_gettoknowyou_history] SUBMITTED start=%s finish=%s updated=%s answer_id=%s session_key=%s",
            start_history_id,
            finish_history_id,
            updated_count,
            finish_row.answer_id,
            session_key,
        )

        return {
            "success": True,
            "start_history_id": start_history_id,
            "finish_history_id": finish_history_id,
            "updated_count": updated_count,
            "answer_id": finish_row.answer_id,
        }


async def complete_gettoknowyou(start_history_id: int, finish_history_id: int, session_key: str = None):
    result = await mark_gettoknowyou_history(
        start_history_id,
        finish_history_id,
        session_key=session_key,
    )

    if not result.get("success"):
        logger.warning(
            "[complete_gettoknowyou] Failed start=%s finish=%s reason=%s",
            start_history_id,
            finish_history_id,
            result.get("reason"),
        )

        return result

    logger.info(
        "[complete_gettoknowyou] Completed start=%s finish=%s updated=%s",
        result.get("start_history_id"),
        result.get("finish_history_id"),
        result.get("updated_count"),
    )

    return result


@database_sync_to_async
def get_last_activity(session_id: int):
    return History.objects.filter(
        session_id=session_id
    ).aggregate(
        last=Max("created_at")
    )["last"]


@database_sync_to_async
def update_user_session_audio_from_history(session_key: str):
    try:
        total_audio = (
            History.objects.filter(
                session__session_key=session_key
            )
            .aggregate(
                total=Sum("user_audio_length")
            )
            .get("total")
            or 0
        )

        UserSession.objects.filter(
            session_key=session_key
        ).update(
            total_user_audio_length=total_audio
        )

        return total_audio

    except Exception:
        logger.warning(
            "[update_user_session_audio_from_history] Failed to update session audio total for %s",
            session_key,
        )

        return 0


def get_user_guardrail_history_count(
    user_id,
    guardrail_id,
):
    return History.objects.filter(
        user_id=user_id,
        guardrail__guardrail_id=guardrail_id,
    ).count()