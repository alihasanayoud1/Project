"""Logs every chat event in and out of the gRPC transports (native and gRPC-Web).

One line per event on the "aiflow.grpc_api.events" logger, e.g.

    grpc IN  message      session=session_k3j9 user=302 via=send   {"content": [{"type": "input_text", "text": "Hi"}]}
    grpc OUT turn_ended   session=session_k3j9 user=302            {"turn_id": 2, "output_text": "Hello!", ...}

text_delta events are logged at DEBUG (the full reply is in text_done and
turn_ended); everything else at INFO. The same fields are attached as
`extra` (grpc_direction, event_type, session_key, user_id) for Azure Monitor.
"""
import json
import logging

logger = logging.getLogger("aiflow.grpc_api.events")

# Turn the event log on or off.
LOG_EVENTS = True
# Include message text; False logs "<N chars>" instead.
LOG_CONTENT = True
# Cut long strings to this length.
MAX_CHARS = 1000

# Fields that carry what the user wrote or what KAION replied.
_CONTENT_FIELDS = {"text", "delta", "input_text", "output_text", "output", "original_text"}


def _clean(value, key=None):
    if isinstance(value, dict):
        return {k: _clean(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v, key) for v in value]
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    if isinstance(value, str):
        if not LOG_CONTENT and key in _CONTENT_FIELDS:
            return f"<{len(value)} chars>"
        if len(value) > MAX_CHARS:
            return value[:MAX_CHARS] + f"... <+{len(value) - MAX_CHARS} chars>"
    return value


def _log(direction, session, event, via=None):
    if not LOG_EVENTS:
        return
    event_type = event.get("type") or "?"
    level = logging.DEBUG if event_type == "text_delta" else logging.INFO
    if not logger.isEnabledFor(level):
        return

    fields = {k: v for k, v in event.items() if k != "type"}
    session_key = session.session_key or event.get("session_id")
    user_id = session.user_id or event.get("user_id")
    payload = json.dumps(_clean(fields), ensure_ascii=False, default=str)
    via_part = f" via={via}" if via else ""
    logger.log(
        level,
        "grpc %-3s %-16s session=%s user=%s%s peer=%s %s",
        direction, event_type, session_key, user_id, via_part,
        (getattr(session, "scope", None) or {}).get("client"), payload,
        extra={
            "grpc_direction": direction.lower(),
            "event_type": event_type,
            "session_key": session_key,
            "user_id": user_id,
        },
    )


def log_in(session, event: dict, via: str):
    """A client event reached the session (via="stream" or "send")."""
    _log("IN", session, event, via)


def log_out(session, event: dict):
    """A server event is being sent to the client."""
    _log("OUT", session, event)


def log_send_rejected(session_id, event: dict, status, details):
    """A Send call was refused before reaching any session."""
    if LOG_EVENTS:
        logger.warning(
            "grpc IN  %-16s session=%s via=send REJECTED status=%s: %s",
            event.get("type") or "?", session_id, getattr(status, "name", status), details,
            extra={"grpc_direction": "in", "event_type": event.get("type"), "session_key": session_id},
        )
