"""Plumbing shared by the native gRPC and the gRPC-Web transports.

QueuedChatSession runs ChatSessionCore with an outbox the transport drains:
events the core sends become ChatServerEvent messages in the outbox, and
close() ends the stream.

Two kinds of input reach a session through the Channels layer, so they work
across processes and pods:
  * "emotion.signal" from views.py (group = session_key), as before;
  * "chat.input" from Send (group = input_group(session_id)), for clients
    that cannot keep a request stream open (browsers / gRPC-Web).
"""
import asyncio
import hashlib
import logging

import grpc
from channels.layers import get_channel_layer

from aiflow.consumers.chat.session import ChatSessionCore
from aiflow.consumers.utils.ws_auth import authenticate_ws_token
from aiflow.grpc_api.convert import dict_to_server_event
from aiflow.grpc_api.event_log import log_in, log_out, log_send_rejected

logger = logging.getLogger(__name__)

CLOSE = object()

# Session close code -> gRPC status the stream ends with.
CLOSE_STATUS = {
    1000: (grpc.StatusCode.OK, ""),
    1001: (grpc.StatusCode.OK, ""),
    1006: (grpc.StatusCode.CANCELLED, "client went away"),
    4401: (grpc.StatusCode.UNAUTHENTICATED, "missing token"),
    4403: (grpc.StatusCode.PERMISSION_DENIED, "invalid token"),
    1011: (grpc.StatusCode.INTERNAL, "session ended after a fatal error"),
}

# Client events Send may deliver (init only travels on Session / Connect).
SENDABLE_TYPES = {"message", "interrupted", "kps_start", "kps_end"}


def close_status(code):
    return CLOSE_STATUS.get(code, (grpc.StatusCode.UNKNOWN, f"closed with code {code}"))


class ClientDisconnected(Exception):
    """Raised by send_event once the stream is closed. The name is what
    provider_faults.is_client_gone() matches on."""


def extract_token(pairs) -> str | None:
    """Token from gRPC metadata or HTTP headers: (name, value) pairs."""
    values = {}
    for key, value in pairs or ():
        if isinstance(key, bytes):
            key = key.decode("latin-1")
        if isinstance(value, bytes):
            value = value.decode("utf-8", "ignore")
        values[key.lower()] = value

    raw = (values.get("authorization") or "").strip()
    if raw:
        parts = raw.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() in ("token", "bearer"):
            return parts[1].strip() or None

    return values.get("token") or values.get("access_token") or None


def _token_hash(token) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def input_group(session_id: str) -> str:
    # Channels group names allow only [a-zA-Z0-9._-]; session ids are client-chosen.
    return "chat-input." + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:40]


async def deliver_client_event(session_id, token, event: dict):
    """Send: authorize, then hand one client event to the live session.

    Returns (grpc.StatusCode, details, accepted)."""
    status, details, accepted = await _deliver_client_event(session_id, token, event)
    if status != grpc.StatusCode.OK:
        log_send_rejected(session_id, event, status, details)
    return status, details, accepted


async def _deliver_client_event(session_id, token, event: dict):
    if not session_id:
        return grpc.StatusCode.INVALID_ARGUMENT, "session_id is required", False
    if event.get("type") not in SENDABLE_TYPES:
        return (
            grpc.StatusCode.INVALID_ARGUMENT,
            "event must be one of: " + ", ".join(sorted(SENDABLE_TYPES)) + " (init goes on Connect)",
            False,
        )

    try:
        is_valid, _, auth_source = await authenticate_ws_token(token)
    except Exception:
        logger.exception("authenticate_ws_token raised an unexpected exception")
        return grpc.StatusCode.INTERNAL, "auth check failed", False
    if not is_valid:
        if auth_source == "missing_token":
            return grpc.StatusCode.UNAUTHENTICATED, "missing token", False
        return grpc.StatusCode.PERMISSION_DENIED, "invalid token", False

    layer = get_channel_layer()
    if layer is None:
        return grpc.StatusCode.UNAVAILABLE, "no channel layer configured", False

    await layer.group_send(input_group(session_id), {
        "type": "chat.input",
        "event": event,
        "token_hash": _token_hash(token),
    })
    return grpc.StatusCode.OK, "", True


class QueuedChatSession(ChatSessionCore):
    def __init__(self, peer: str):
        self.scope = {"type": "grpc", "client": peer}
        self.channel_name = None
        self.close_code = None
        self._closed = False
        self._outbox: asyncio.Queue = asyncio.Queue()
        self._dispatch_lock = asyncio.Lock()
        self._layer = None
        self._listener_task = None
        self._input_group = None
        self._init_state()

    async def send_event(self, payload: dict):
        if self._closed:
            raise ClientDisconnected("stream already closed")
        log_out(self, payload)
        self._outbox.put_nowait(dict_to_server_event(payload))

    async def close(self, code=1000):
        if self._closed:
            return
        self._closed = True
        self.close_code = code
        self._outbox.put_nowait(CLOSE)

    async def outgoing(self):
        while True:
            item = await self._outbox.get()
            if item is CLOSE:
                return
            yield item

    async def dispatch(self, msg: dict):
        """Handle one client event; events are handled one at a time."""
        async with self._dispatch_lock:
            log_in(self, msg, via="stream")
            await self.handle_client_message(msg)

    async def open_channel(self):
        """Allocate this session's channel name (Channels does this per
        WebSocket connection) and start receiving channel-layer messages."""
        self._layer = get_channel_layer()
        if self._layer is None:
            return
        self.channel_name = await self._layer.new_channel()
        self._listener_task = asyncio.create_task(self._listen_channel_layer(self._layer))

    async def accept_input_from(self, session_id):
        """Receive the client events Send publishes for this session id.
        Joined before init is handled, so nothing sent right after
        init_success is lost."""
        if self._layer is None or not session_id:
            return
        self._input_group = input_group(session_id)
        await self._layer.group_add(self._input_group, self.channel_name)

    async def _listen_channel_layer(self, layer):
        handlers = {"emotion.signal": self.emotion_signal, "chat.input": self._on_chat_input}
        while True:
            message = await layer.receive(self.channel_name)
            handler = handlers.get(message.get("type"))
            if handler is None:
                logger.warning(
                    "Ignoring unknown channel-layer message (session_key=%s type=%s)",
                    self.session_key, message.get("type"),
                )
                continue
            try:
                async with self._dispatch_lock:
                    await handler(message)
            except Exception:
                logger.exception(
                    "Channel-layer handler failed (session_key=%s type=%s)",
                    self.session_key, message.get("type"),
                )

    async def _on_chat_input(self, message):
        # Only the token that opened the session may drive it.
        if message.get("token_hash") != _token_hash(self.token):
            logger.warning("Rejected Send with a different token (session_key=%s)", self.session_key)
            return
        event = message.get("event") or {}
        if event.get("type") not in SENDABLE_TYPES:
            return
        log_in(self, event, via="send")
        await self.handle_client_message(event)

    async def teardown(self, task: asyncio.Task | None = None):
        # Let the event being handled finish before tearing down
        # (cancelling init midway would leave the session half set up).
        async with self._dispatch_lock:
            if task is not None:
                task.cancel()
        if task is not None:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

        try:
            await self.shutdown(self.close_code if self.close_code is not None else 1006)
        finally:
            if self._input_group and self._layer:
                try:
                    await self._layer.group_discard(self._input_group, self.channel_name)
                except Exception:
                    logger.exception("Error leaving input group (session_key=%s)", self.session_key)
            if self._listener_task:
                self._listener_task.cancel()
                try:
                    await self._listener_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    logger.exception("Channel-layer listener failed (session_key=%s)", self.session_key)
