"""Step-by-step conversation messages (ChatMessage): user, bot, tool, error.

The chat session collects a turn's steps in memory (see
consumers/utils/turn_state.py) and they are written together when the turn
is saved, linked to its History row. Errors are written as they happen.
"""
import json
import logging

from channels.db import database_sync_to_async
from django.utils import timezone

from aiflow.models import ChatMessage, ChatMessageType, UserSession

logger = logging.getLogger(__name__)

MAX_STORED_CHARS = 20000


def _clean(value):
    """JSON-safe, NUL-free (Postgres rejects \\x00), long strings capped."""
    if isinstance(value, str):
        value = value.replace("\x00", "")
        return value if len(value) <= MAX_STORED_CHARS else value[:MAX_STORED_CHARS] + "…"
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clean(str(value))


def parse_tool_value(value):
    """Tool arguments arrive as a JSON string and outputs as str/dict/object;
    store parsed JSON when it is JSON, the text otherwise."""
    if isinstance(value, str):
        try:
            return _clean(json.loads(value))
        except (TypeError, ValueError):
            return _clean(value)
    try:
        return _clean(json.loads(json.dumps(value, default=str)))
    except (TypeError, ValueError):
        return _clean(str(value))


def new_step(message_type, content="", **fields):
    return {"type": message_type, "content": content, "created_at": timezone.now(), **fields}


def _row(session, user_id, turn_id, history_id, position, step):
    return ChatMessage(
        session=session,
        user_id=user_id,
        history_id=history_id,
        turn_id=turn_id,
        position=position,
        message_type=step["type"],
        content=_clean(step.get("content") or ""),
        tool_name=step.get("tool_name") or "",
        tool_call_id=step.get("tool_call_id") or "",
        tool_input=step.get("tool_input"),
        tool_output=step.get("tool_output"),
        error_code=step.get("error_code") or "",
        metadata=_clean(step.get("metadata") or {}),
        created_at=step["created_at"],
    )


@database_sync_to_async
def save_turn_messages(session_key, user_id, turn_id, steps, history_id=None):
    session = UserSession.objects.filter(session_key=session_key).first()
    if session is None:
        logger.warning("[save_turn_messages] Session not found: %s", session_key)
        return 0

    rows = []
    for step in steps:
        if step["type"] == ChatMessageType.BOT:
            step = {**step, "content": (step.get("content") or "").strip()}
            if not step["content"]:
                continue  # e.g. only the "\n\n" separator sent after a tool call
        rows.append(_row(session, user_id, turn_id, history_id, len(rows), step))
    ChatMessage.objects.bulk_create(rows)
    return len(rows)


@database_sync_to_async
def save_error_message(session_key, user_id, code, message, *, details=None, fatal=False, turn_id=None):
    session = UserSession.objects.filter(session_key=session_key).first()
    if session is None:
        return None
    step = new_step(
        ChatMessageType.ERROR, message, error_code=code,
        metadata={"fatal": fatal, **({"details": parse_tool_value(details)} if details else {})},
    )
    row = _row(session, user_id, turn_id, None, 0, step)
    row.save()
    return row.id
