import json
import struct
import logging
import asyncio
import time

from aiflow.consumers.utils.client_time import build_client_time_context, save_client_time_context
from aiflow.consumers.utils.reliability import reliability_store
from aiflow.consumers.utils.force_end_turn import handle_client_interrupt
from aiflow.core.database import is_session_not_existing
from aiflow.workflow.prompts.version import prompt_module
from agents.realtime.model_inputs import RealtimeModelSendRawMessage

logger = logging.getLogger(__name__)
KPS_MODE_PROMPT = prompt_module("kps").KPS_MODE_PROMPT


async def handle_audio(session, msg):
    data = msg.get("data", [])
    if not data or not all(isinstance(x, int) for x in data):
        await session.send(text_data=json.dumps({"type": "error", "message": "Invalid audio data"}))
        return

    audio_bytes = struct.pack(f"{len(data)}h", *data)
    
    session.audio_chunks_input.append(audio_bytes)
    session.chunk_received_count += 1

    if reliability_store.enabled and session.session_key:
        chunk_id = await reliability_store.next_chunk_id(session.session_key, session.turn_id)
    else:
        chunk_id = session.chunk_received_count

    if not session._is_session_connected():
        queued = False
        if reliability_store.enabled and session.session_key:
            queued = await reliability_store.enqueue_pending_chunk(
                session.session_key, session.turn_id, chunk_id, audio_bytes
            )
        if not queued:
            session.chunk_dropped_count += 1
            logger.warning(
                "Audio chunk dropped before AI session connected",
                extra={"session_key": session.session_key, "turn_id": session.turn_id, "chunk_id": chunk_id},
            )
        return

    if reliability_store.enabled and session.session_key:
        pending = await reliability_store.pop_pending_chunks(session.session_key, session.turn_id)
        for item in pending:
            try:
                pending_chunk_id, pending_audio = item
            except (ValueError, TypeError) as e:
                logger.warning("Malformed pending chunk, skipping: %s", e)
                continue
            try:
                await session.session.send_audio(pending_audio)
                await reliability_store.mark_chunk_sent(session.session_key, session.turn_id, pending_chunk_id)
                session.chunk_forwarded_count += 1
            except Exception as e:
                logger.warning("Pending audio replay failed: %s", e)
                await reliability_store.enqueue_pending_chunk(
                    session.session_key, session.turn_id, pending_chunk_id, pending_audio
                )
                return

    try:
        await session.session.send_audio(audio_bytes)
        session.chunk_forwarded_count += 1
        if reliability_store.enabled and session.session_key:
            await reliability_store.mark_chunk_sent(session.session_key, session.turn_id, chunk_id)
    except Exception as e:
        error_str = str(e)
        logger.warning("Audio send failed: %s", error_str)
        is_session_expired = "1001" in error_str or "maximum duration" in error_str.lower()
        if is_session_expired:
            session.session_active = False
            await session.send_error_event(
                message="Session expired: OpenAI 30-minute limit reached. Please start a new session.",
                code="session_expired",
                details=error_str,
                fatal=True,
            )
        else:
            if reliability_store.enabled and session.session_key:
                await reliability_store.enqueue_pending_chunk(session.session_key, session.turn_id, chunk_id, audio_bytes)
            await session.send_error_event(
                message="Audio send failed",
                code="handle_audio_error",
                details=error_str,
                fatal=True,
            )


async def handle_message(session, msg):
    if not session.session_active:
        return

    content = list(msg.get("content", []) or [])
    user_msg = {"type": "message", "role": "user", "content": content}

    async with session.message_send_lock:
        try:
            if getattr(session, "response_in_progress", False):
                await handle_client_interrupt(session)
                response_idle_event = getattr(
                    session, "response_idle_event", None
                )
                if response_idle_event is not None:
                    await asyncio.wait_for(response_idle_event.wait(), timeout=10)

            await session.session.send_message(user_msg)
        except asyncio.TimeoutError:
            logger.warning(
                "Timed out waiting for active realtime response to stop "
                "(session_key=%s)",
                session.session_key,
            )
            await session.send_error_event(
                message="The previous response is still finishing. Please try again.",
                code="response_interrupt_timeout",
            )
        except Exception as e:
            logger.warning("Message send failed: %s", e)
            await session.send_error_event(
                message="Message send failed",
                code="message_send_failed",
                details=str(e),
                fatal=True
            )


async def apply_kps_instructions(realtime_session, enable: bool):
    """Add or remove the KPS block in the current agent's system prompt.

    update_agent re-sends the session's base settings (voice, VAD,
    transcription) with the agent's instructions and tools, so only the prompt
    changes.
    """
    agent = realtime_session._current_agent
    base = getattr(agent, "base_instructions", None)
    if base is None:
        base = agent.base_instructions = agent.instructions
    agent.instructions = KPS_MODE_PROMPT + "\n\n" + base if enable else base
    await realtime_session.update_agent(agent)


async def request_mode_reply(session):
    """Ask the model to speak without a user message (KPS opener)."""
    session.awaiting_mode_reply = True
    await session.session.model.send_event(
        RealtimeModelSendRawMessage(message={"type": "response.create"})
    )


async def handle_kps_mode(session, enable: bool):
    """Move the conversation onto or off the KPS screen ("kps_start"/"kps_end").

    Same socket, provider session and agent: KAION keeps the conversation and
    its prompt (which already holds the user's NPS/KPI snapshot). The KPS block
    is added to / removed from the system prompt (apply_kps_instructions).
    """
    ack = {"type": "kps_started" if enable else "kps_ended"}
    if session.kps_mode == enable:
        await session._send_client_event(ack)
        return

    try:
        # Stop a reply from the previous screen before switching.
        if getattr(session, "response_in_progress", False):
            await handle_client_interrupt(session)

        await apply_kps_instructions(session.session, enable)
        session.kps_mode = enable
        logger.info(
            "KPS mode %s (session_key=%s)",
            "started" if enable else "ended", session.session_key,
        )

        await session._send_client_event(ack)

        if enable:
            # KAION speaks first on the KPS screen. If the cancelled reply is
            # still closing, the provider would reject a new response, so it
            # is requested on that reply's response.done instead (events.py).
            if getattr(session, "response_in_progress", False):
                session.pending_mode_reply = True
            else:
                await request_mode_reply(session)
        else:
            # KAION waits for the user after leaving the KPS screen.
            session.pending_mode_reply = False

    except Exception as e:
        logger.exception(
            "KPS mode change failed (session_key=%s enable=%s)",
            session.session_key, enable,
        )
        await session.send_error_event(
            message="KPS mode change failed",
            code="kps_mode_failed",
            details=str(e),
        )


async def handle_init(session, msg, SessionManager, InitSessionSerializer, USE_AZUR, PROMPT):
    serializer = InitSessionSerializer(data=msg)

    if not serializer.is_valid():
        await session.send_error_event(
            message="Invalid init payload",
            code="invalid_init_payload",
            details=serializer.errors,
            fatal=True
        )
        return

    data = serializer.validated_data

    session.session_key = data["session_id"]
    session.client_session_id = data["session_id"]
    session.user_id = data["user_id"]
    session.client_time_context = build_client_time_context(data)
    session.agent = None

    is_session_available = await is_session_not_existing(
        session.session_key,
        session.user_id
    )

    if not is_session_available:
        await session.send_error_event(
            message="Session already exists",
            code="session_already_exists",
            fatal=True
        )
        return

    try:

        if USE_AZUR:
            session_obj, session_context, error = await asyncio.wait_for(
                SessionManager.create_session_azure(
                    session.session_key,
                    session.user_id,
                    session.agent,
                    session.token,
                    client_time_context=session.client_time_context,
                ),
                timeout=15
            )
        else:
            session_obj, session_context, error = await asyncio.wait_for(
                SessionManager.create_session(
                    session.session_key,
                    session.user_id,
                    session.agent,
                    session.token,
                    client_time_context=session.client_time_context,
                ),
                timeout=15
            )

    except asyncio.TimeoutError:
        await session.send_error_event(
            message="Session handshake timed out",
            code="session_timeout",
            fatal=True
        )
        return

    if error:
        error_code = error.get("code", "session_create_failed")
        error_message = error.get("message", "Failed to create session")

        await session.send_error_event(
            message=error_message,
            code=error_code,
            details=error,
            fatal=True
        )
        return

    if not session_obj:
        await session.send_error_event(
            message="Failed to create session",
            code="session_create_failed",
            fatal=True
        )
        return

    if session.client_time_context:
        await save_client_time_context(
            session.session_key,
            session.client_time_context,
        )
    
    session.session = session_obj
    session.session_context = session_context
    session.session_active = True
    session.session_started_at = time.monotonic()
    session.session_ready.set()

    try:
        await session.send(text_data=json.dumps({
            "type": "init_success"
        }))
    except Exception:
        pass

    session.is_interrupted = False
    session.event_task = asyncio.create_task(session._process_events())
