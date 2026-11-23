"""gRPC-Web endpoint for browsers, served by the Django ASGI app (uvicorn).

Browsers cannot speak native gRPC (HTTP/2 trailers), so app.js uses the
gRPC-Web protocol on the same host and port as the page:

    POST /aiflow.chat.v1.Chat/Connect    ClientEvent{init} -> stream ChatServerEvent
    POST /aiflow.chat.v1.Chat/Send       ClientEvent       -> SendResponse

Binary gRPC-Web only (content-type application/grpc-web or
application/grpc-web+proto). Every message, and the final trailers, is a
length-prefixed frame in the response body. The session itself is the same
QueuedChatSession the native gRPC server runs (aiflow/grpc_api/transport.py).

GrpcWebGateway wraps the Django HTTP app; other paths pass through unchanged.
"""
import asyncio
import logging
import struct
from urllib.parse import quote

import grpc

from aiflow.grpc_api import chat_pb2 as pb
from aiflow.grpc_api.convert import client_event_to_dict
from aiflow.grpc_api.transport import (
    QueuedChatSession,
    close_status,
    deliver_client_event,
    extract_token,
)

logger = logging.getLogger(__name__)

PATH_PREFIX = "/aiflow.chat.v1.Chat/"
MAX_REQUEST_BYTES = 1024 * 1024

_RESPONSE_HEADERS = [
    (b"content-type", b"application/grpc-web+proto"),
    (b"cache-control", b"no-cache"),
    (b"x-accel-buffering", b"no"),  # stop nginx from buffering the stream
    (b"access-control-allow-origin", b"*"),
    (b"access-control-expose-headers", b"grpc-status, grpc-message"),
]
_PREFLIGHT_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-methods", b"POST, OPTIONS"),
    (b"access-control-allow-headers", b"authorization, content-type, x-grpc-web, x-user-agent, grpc-timeout"),
    (b"access-control-max-age", b"86400"),
]


def _frame(flag: int, payload: bytes) -> bytes:
    return struct.pack(">BI", flag, len(payload)) + payload


def _trailers(status: grpc.StatusCode, message: str = "") -> bytes:
    text = f"grpc-status:{status.value[0]}\r\ngrpc-message:{quote(message or '')}\r\n"
    return _frame(0x80, text.encode("ascii"))


def _first_message(body: bytes) -> bytes | None:
    if len(body) < 5 or body[0] & 0x80:
        return None
    (length,) = struct.unpack(">I", body[1:5])
    if len(body) < 5 + length:
        return None
    return body[5:5 + length]


async def _read_body(receive) -> bytes | None:
    """Whole request body, or None if the client went away first."""
    chunks, size = [], 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > MAX_REQUEST_BYTES:
            raise ValueError("request too large")
        chunks.append(chunk)
        if not message.get("more_body"):
            return b"".join(chunks)


class GrpcWebGateway:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(PATH_PREFIX):
            await self._handle(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    async def _plain(self, send, status, text):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain")] + _PREFLIGHT_HEADERS[:1]})
        await send({"type": "http.response.body", "body": text.encode()})

    async def _handle(self, scope, receive, send):
        method = scope["path"][len(PATH_PREFIX):]
        if scope["method"] == "OPTIONS":
            await send({"type": "http.response.start", "status": 204, "headers": _PREFLIGHT_HEADERS})
            await send({"type": "http.response.body", "body": b""})
            return
        if scope["method"] != "POST" or method not in ("Connect", "Send"):
            await self._plain(send, 404, "unknown method")
            return

        headers = scope.get("headers") or []
        content_type = dict(headers).get(b"content-type", b"").decode("latin-1")
        if content_type not in ("application/grpc-web", "application/grpc-web+proto"):
            await self._plain(send, 415, "use application/grpc-web+proto")
            return

        try:
            body = await _read_body(receive)
        except ValueError:
            await self._plain(send, 413, "request too large")
            return
        if body is None:
            return

        await send({"type": "http.response.start", "status": 200, "headers": _RESPONSE_HEADERS})
        payload = _first_message(body)
        if payload is None:
            await self._end(send, grpc.StatusCode.INVALID_ARGUMENT, "malformed gRPC-Web request")
            return

        token = extract_token(headers)
        try:
            if method == "Send":
                await self._send_rpc(send, payload, token)
            else:
                await self._connect_rpc(scope, receive, send, payload, token)
        except Exception:
            logger.exception("gRPC-Web %s failed", method)
            await self._end(send, grpc.StatusCode.INTERNAL, "internal error")

    async def _end(self, send, status, message=""):
        await send({"type": "http.response.body", "body": _trailers(status, message), "more_body": False})

    async def _send_rpc(self, send, payload, token):
        try:
            event = client_event_to_dict(pb.ClientEvent.FromString(payload))
        except Exception:
            await self._end(send, grpc.StatusCode.INVALID_ARGUMENT, "invalid ClientEvent")
            return
        status, details, accepted = await deliver_client_event(event.pop("session_id", ""), token, event)
        if status != grpc.StatusCode.OK:
            await self._end(send, status, details)
            return
        reply = pb.SendResponse(accepted=accepted).SerializeToString()
        await send({"type": "http.response.body", "body": _frame(0x00, reply), "more_body": True})
        await self._end(send, grpc.StatusCode.OK)

    async def _connect_rpc(self, scope, receive, send, payload, token):
        try:
            init = client_event_to_dict(pb.ClientEvent.FromString(payload))
        except Exception:
            init = {}
        if init.get("type") != "init":
            await self._end(send, grpc.StatusCode.INVALID_ARGUMENT, "Connect takes the init event")
            return

        client = scope.get("client") or ("", 0)
        conn = QueuedChatSession(f"grpc-web:{client[0]}:{client[1]}")
        close_code = await conn.authenticate(token)
        if close_code is not None:
            await self._end(send, *close_status(close_code))
            return

        logger.info("gRPC-Web chat connect opened (client=%s)", conn.scope["client"])
        await conn.open_channel()
        await conn.accept_input_from(init.get("session_id"))
        task = asyncio.create_task(conn.dispatch(init))

        async def watch_disconnect():
            while (await receive())["type"] != "http.disconnect":
                pass
            await conn.close(1006)

        watcher = asyncio.create_task(watch_disconnect())
        try:
            async for event in conn.outgoing():
                await send({
                    "type": "http.response.body",
                    "body": _frame(0x00, event.SerializeToString()),
                    "more_body": True,
                })
        finally:
            watcher.cancel()
            await conn.close(1006)
            await asyncio.shield(asyncio.ensure_future(conn.teardown(task)))

        await self._end(send, *close_status(conn.close_code))
