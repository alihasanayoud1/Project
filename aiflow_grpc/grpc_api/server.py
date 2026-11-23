"""Chat gRPC server (run with `python manage.py run_grpc`)."""
import asyncio
import concurrent.futures
import logging
import signal

import grpc

from aiflow.grpc_api import chat_pb2_grpc
from aiflow.grpc_api.servicer import ChatServicer

logger = logging.getLogger(__name__)

# Server ping interval, like uvicorn --ws-ping-interval.
KEEPALIVE_SECONDS = 10
# Max message size in either direction.
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
# Time given to live sessions on SIGTERM.
SHUTDOWN_GRACE_SECONDS = 30
# Same as chatbot settings' DB_POOL_MAX_SIZE default.
DB_POOL_MAX_SIZE = 20


def _server_options():
    keepalive_ms = KEEPALIVE_SECONDS * 1000
    max_bytes = MAX_MESSAGE_BYTES
    return [
        ("grpc.keepalive_time_ms", keepalive_ms),
        ("grpc.keepalive_timeout_ms", keepalive_ms),
        ("grpc.keepalive_permit_without_calls", 1),
        ("grpc.http2.min_ping_interval_without_data_ms", 5000),
        ("grpc.http2.max_pings_without_data", 0),
        ("grpc.max_receive_message_length", max_bytes),
        ("grpc.max_send_message_length", max_bytes),
    ]


async def serve(host: str, port: int):
    # Same reasoning as asgi.py: sync_to_async DB work must not be starved
    # by the default (small) thread pool.
    asyncio.get_running_loop().set_default_executor(
        concurrent.futures.ThreadPoolExecutor(max_workers=DB_POOL_MAX_SIZE)
    )

    server = grpc.aio.server(options=_server_options())
    chat_pb2_grpc.add_ChatServicer_to_server(ChatServicer(), server)
    address = f"{host}:{port}"
    server.add_insecure_port(address)
    await server.start()
    logger.info("Chat gRPC server listening on %s", address)
    print(f"Chat gRPC server listening on {address}", flush=True)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass  # Windows: Ctrl+C raises KeyboardInterrupt instead

    waiter = asyncio.create_task(server.wait_for_termination())
    stopper = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        logger.info("Stopping chat gRPC server (grace=%ss)", SHUTDOWN_GRACE_SECONDS)
        await server.stop(SHUTDOWN_GRACE_SECONDS)
        stopper.cancel()
