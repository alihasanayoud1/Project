from google.protobuf import struct_pb2 as _struct_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class SendResponse(_message.Message):
    __slots__ = ("accepted",)
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    accepted: bool
    def __init__(self, accepted: _Optional[bool] = ...) -> None: ...

class ClientEvent(_message.Message):
    __slots__ = ("type", "session_id", "user_id", "client_time", "client_utc", "utc_offset_minutes", "timezone", "content", "client_message_id")
    TYPE_FIELD_NUMBER: _ClassVar[int]
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    USER_ID_FIELD_NUMBER: _ClassVar[int]
    CLIENT_TIME_FIELD_NUMBER: _ClassVar[int]
    CLIENT_UTC_FIELD_NUMBER: _ClassVar[int]
    UTC_OFFSET_MINUTES_FIELD_NUMBER: _ClassVar[int]
    TIMEZONE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    CLIENT_MESSAGE_ID_FIELD_NUMBER: _ClassVar[int]
    type: str
    session_id: str
    user_id: int
    client_time: str
    client_utc: str
    utc_offset_minutes: int
    timezone: str
    content: _containers.RepeatedCompositeFieldContainer[ContentPart]
    client_message_id: str
    def __init__(self, type: _Optional[str] = ..., session_id: _Optional[str] = ..., user_id: _Optional[int] = ..., client_time: _Optional[str] = ..., client_utc: _Optional[str] = ..., utc_offset_minutes: _Optional[int] = ..., timezone: _Optional[str] = ..., content: _Optional[_Iterable[_Union[ContentPart, _Mapping]]] = ..., client_message_id: _Optional[str] = ...) -> None: ...

class ContentPart(_message.Message):
    __slots__ = ("type", "text", "image_url", "detail")
    TYPE_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    IMAGE_URL_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    type: str
    text: str
    image_url: str
    detail: str
    def __init__(self, type: _Optional[str] = ..., text: _Optional[str] = ..., image_url: _Optional[str] = ..., detail: _Optional[str] = ...) -> None: ...

class ChatServerEvent(_message.Message):
    __slots__ = ("type", "turn_id", "response_id", "client_message_id", "seq", "delta", "text", "interrupted", "input_text", "output_text", "is_harmful", "harmful_result", "agent", "from_agent", "to_agent", "tool", "output", "session_id", "game_result", "code", "message", "fatal", "details", "extra")
    TYPE_FIELD_NUMBER: _ClassVar[int]
    TURN_ID_FIELD_NUMBER: _ClassVar[int]
    RESPONSE_ID_FIELD_NUMBER: _ClassVar[int]
    CLIENT_MESSAGE_ID_FIELD_NUMBER: _ClassVar[int]
    SEQ_FIELD_NUMBER: _ClassVar[int]
    DELTA_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    INTERRUPTED_FIELD_NUMBER: _ClassVar[int]
    INPUT_TEXT_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_TEXT_FIELD_NUMBER: _ClassVar[int]
    IS_HARMFUL_FIELD_NUMBER: _ClassVar[int]
    HARMFUL_RESULT_FIELD_NUMBER: _ClassVar[int]
    AGENT_FIELD_NUMBER: _ClassVar[int]
    FROM_AGENT_FIELD_NUMBER: _ClassVar[int]
    TO_AGENT_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_FIELD_NUMBER: _ClassVar[int]
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    GAME_RESULT_FIELD_NUMBER: _ClassVar[int]
    CODE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    FATAL_FIELD_NUMBER: _ClassVar[int]
    DETAILS_FIELD_NUMBER: _ClassVar[int]
    EXTRA_FIELD_NUMBER: _ClassVar[int]
    type: str
    turn_id: int
    response_id: str
    client_message_id: str
    seq: int
    delta: str
    text: str
    interrupted: bool
    input_text: str
    output_text: str
    is_harmful: bool
    harmful_result: _struct_pb2.Struct
    agent: str
    from_agent: str
    to_agent: str
    tool: str
    output: str
    session_id: str
    game_result: _struct_pb2.Value
    code: str
    message: str
    fatal: bool
    details: _struct_pb2.Value
    extra: _struct_pb2.Struct
    def __init__(self, type: _Optional[str] = ..., turn_id: _Optional[int] = ..., response_id: _Optional[str] = ..., client_message_id: _Optional[str] = ..., seq: _Optional[int] = ..., delta: _Optional[str] = ..., text: _Optional[str] = ..., interrupted: _Optional[bool] = ..., input_text: _Optional[str] = ..., output_text: _Optional[str] = ..., is_harmful: _Optional[bool] = ..., harmful_result: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ..., agent: _Optional[str] = ..., from_agent: _Optional[str] = ..., to_agent: _Optional[str] = ..., tool: _Optional[str] = ..., output: _Optional[str] = ..., session_id: _Optional[str] = ..., game_result: _Optional[_Union[_struct_pb2.Value, _Mapping]] = ..., code: _Optional[str] = ..., message: _Optional[str] = ..., fatal: _Optional[bool] = ..., details: _Optional[_Union[_struct_pb2.Value, _Mapping]] = ..., extra: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ...) -> None: ...
