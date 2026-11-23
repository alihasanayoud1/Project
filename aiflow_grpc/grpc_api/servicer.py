"""Native gRPC transport for the text chat session (aiflow/chat/session.py).

  * Session: one two-way stream per conversation (native clients).
  * Connect + Send: the same conversation split for clients without client
    streaming (browsers use these over gRPC-Web, see grpc_web.py).

Client events are handled one at a time; replies run as background turns, so
an interrupt can arrive mid-reply. Emotion signals arrive through the Channels
layer, so views.py reaches these sessions by session_key as it always has.
"""
import asyncio
import logging

import grpc

from aiflow.grpc_api import chat_pb2, chat_pb2_grpc
from aiflow.grpc_api.convert import client_event_to_dict
from aiflow.grpc_api.transport import (
    QueuedChatSession,
    close_status,
    deliver_client_event,
    extract_token,
)

logger = logging.getLogger(__name__)


class GrpcChatSession(QueuedChatSession):
    async def pump_requests(self, request_iterator):
        """Read client events until the client half-closes or we close."""
        try:
            async for request in request_iterator:
                await self.dispatch(client_event_to_dict(request))
                if self._closed:
                    return
            await self.close(1000)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("gRPC request stream failed (session_key=%s)", self.session_key, exc_info=True)
            await self.close(1006)


async def _stream_session(conn, context, task):
    """Stream the outbox to the client, then tear the session down."""
    try:
        async for event in conn.outgoing():
            yield event
    finally:
        # No-op if the session already closed; otherwise the client went
        # away (cancelled call / dropped connection).
        await conn.close(1006)
        # Shielded: the save/close bookkeeping must finish even when the
        # client cancelled the call.
        await asyncio.shield(asyncio.ensure_future(conn.teardown(task)))

    status, details = close_status(conn.close_code)
    if status != grpc.StatusCode.OK:
        context.set_code(status)
        context.set_details(details)


class ChatServicer(chat_pb2_grpc.ChatServicer):
    async def _open(self, context):
        conn = GrpcChatSession(context.peer())
        close_code = await conn.authenticate(extract_token(context.invocation_metadata()))
        if close_code is not None:
            status, details = close_status(close_code)
            await context.abort(status, details)
        return conn

    async def Session(self, request_iterator, context):
        conn = await self._open(context)
        logger.info("gRPC chat session opened (peer=%s)", context.peer())
        await conn.open_channel()
        reader = asyncio.create_task(conn.pump_requests(request_iterator))
        async for event in _stream_session(conn, context, reader):
            yield event

    async def Connect(self, request, context):
        init = client_event_to_dict(request)
        if init.get("type") != "init":
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Connect takes the init event")
        conn = await self._open(context)
        logger.info("gRPC chat connect opened (peer=%s)", context.peer())
        await conn.open_channel()
        await conn.accept_input_from(init.get("session_id"))
        task = asyncio.create_task(conn.dispatch(init))
        async for event in _stream_session(conn, context, task):
            yield event

    async def Send(self, request, context):
        event = client_event_to_dict(request)
        status, details, accepted = await deliver_client_event(
            event.pop("session_id", ""),
            extract_token(context.invocation_metadata()),
            event,
        )
        if status != grpc.StatusCode.OK:
            await context.abort(status, details)
        return chat_pb2.SendResponse(accepted=accepted)
