"""Mapping between the chat session's event dicts and the gRPC messages.

The chat session core (aiflow/consumers/chat/session.py) produces and consumes
plain {"type": ..., ...} dicts. On the wire every event is the same flat shape:
a "type" field plus that event's fields, so the mapping is field by field.
"""
import json
import logging

from google.protobuf import json_format, struct_pb2

from aiflow.grpc_api import chat_pb2 as pb

logger = logging.getLogger(__name__)


def _jsonable(obj):
    return json.loads(json.dumps(obj, default=str))


def _value(obj) -> struct_pb2.Value:
    value = struct_pb2.Value()
    json_format.ParseDict(_jsonable(obj), value)
    return value


def _struct(obj: dict) -> struct_pb2.Struct:
    struct = struct_pb2.Struct()
    json_format.ParseDict(_jsonable(obj), struct)
    return struct


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _str(value) -> str:
    return "" if value is None else str(value)


# ---------------------------------------------------------------- client -> dict

_CLIENT_OPTIONAL = ("user_id", "client_time", "client_utc", "utc_offset_minutes", "timezone", "client_message_id")


def client_event_to_dict(event: pb.ClientEvent) -> dict:
    msg = {"type": event.type or None}
    if event.session_id:
        msg["session_id"] = event.session_id
    for field in _CLIENT_OPTIONAL:
        if event.HasField(field):
            msg[field] = getattr(event, field)
    if event.content or event.type == "message":
        content = []
        for part in event.content:
            item = {"type": part.type}
            for field in ("text", "image_url", "detail"):
                if part.HasField(field):
                    item[field] = getattr(part, field)
            content.append(item)
        msg["content"] = content
    return msg


# ---------------------------------------------------------------- dict -> server

_INT_FIELDS = {"turn_id", "seq"}
_BOOL_FIELDS = {"interrupted", "is_harmful", "fatal"}
_STR_FIELDS = {
    "response_id", "client_message_id", "delta", "text", "input_text", "output_text",
    "agent", "from_agent", "to_agent", "tool", "output", "session_id", "code", "message",
}
_STRUCT_FIELDS = {"harmful_result"}
_VALUE_FIELDS = {"game_result", "details"}
# Session-core key -> proto field name.
_RENAMES = {"from": "from_agent", "to": "to_agent"}


def dict_to_server_event(payload: dict) -> pb.ChatServerEvent:
    event = pb.ChatServerEvent(type=_str(payload.get("type")))
    extra = {}
    for key, value in payload.items():
        if key == "type" or value is None:
            continue
        field = _RENAMES.get(key, key)
        if field in _INT_FIELDS:
            setattr(event, field, _int(value))
        elif field in _BOOL_FIELDS:
            setattr(event, field, bool(value))
        elif field in _STR_FIELDS:
            setattr(event, field, _str(value))
        elif field in _STRUCT_FIELDS and isinstance(value, dict):
            getattr(event, field).CopyFrom(_struct(value))
        elif field in _VALUE_FIELDS:
            getattr(event, field).CopyFrom(_value(value))
        else:
            extra[key] = value
    if extra:
        logger.debug("Chat event %s has fields outside the schema: %s", payload.get("type"), sorted(extra))
        event.extra.CopyFrom(_struct(extra))
    return event
