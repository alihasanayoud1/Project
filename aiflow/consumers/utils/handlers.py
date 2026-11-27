import json
import struct
import logging
import asyncio
import time

from aiflow.consumers.utils.client_time import build_client_time_context, save_client_time_context
from aiflow.consumers.utils.reliability import reliability_store
from aiflow.consumers.utils.force_end_turn import handle_client_interrupt
from aiflow.core.database.sessions import claim_session_for_connect, suspend_session_db
from aiflow.workflow.prompts.version import prompt_module
from agents.realtime.model_inputs import RealtimeModelSendRawMessage

logger = logging.getLogger(__name__)
KPS_MODE_PROMPT = prompt_module("kps").KPS_MODE_PROMPT
KPS_END_PROMPT = prompt_module("kps").KPS_END_PROMPT
KPS_START_NOTE = prompt_module("kps").KPS_START_NOTE
KPS_END_NOTE = prompt_module("kps").KPS_END_NOTE
# App screens that put a block on top of the system prompt. Games put nothing
# there: their guidance is sent into the conversation on each games event
# (game_events.py). One screen at a time: entering one leaves the other.
SCREEN_MODE_PROMPTS = {"kps": KPS_MODE_PROMPT}
# On leaving a screen KAION asks how it went: this block is put on top of the
# prompt of that one reply only (response.instructions), not of the session.
SCREEN_END_PROMPTS = {"kps": KPS_END_PROMPT}
# A system note put into the conversation right before that reply: (mode,
# entering?) -> text. The model follows a fresh note in the conversation far
# better than a block on top of a long prompt, and it stops it from answering
# the last thing said instead of the screen change.
SCREEN_EVENT_NOTES = {
    ("kps", True): KPS_START_NOTE,
    ("kps", False): KPS_END_NOTE,
}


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


async def apply_mode_instructions(realtime_session, mode):
    """Put the block of screen `mode` ("kps") on top of the current agent's
    system prompt, or none for a mode without one (None, "game").

    update_agent re-sends the session's base settings (voice, VAD,
    transcription) with the agent's instructions and tools, so only the prompt
    changes.
    """
    agent = realtime_session._current_agent
    base = getattr(agent, "base_instructions", None)
    if base is None:
        base = agent.base_instructions = agent.instructions
    block = SCREEN_MODE_PROMPTS.get(mode)
    agent.instructions = block + "\n\n" + base if block else base
    await realtime_session.update_agent(agent)


async def apply_kps_instructions(realtime_session, enable: bool):
    """Add or remove the KPS block (kept for existing callers)."""
    await apply_mode_instructions(realtime_session, "kps" if enable else None)


def current_screen_mode(session):
    """The active screen: "kps", "game" (games page) or None."""
    if getattr(session, "game_mode", False):
        return "game"
    if getattr(session, "kps_mode", False):
        return "kps"
    return None


def _set_screen_mode(session, mode):
    session.kps_mode = mode == "kps"
    session.game_mode = mode == "game"
    if mode != "game":
        session.current_game = None
        session.game_question_open = False


def screen_end_reply_message(realtime_session, mode):
    """response.create for KAION's reply after leaving screen `mode`: the
    closing block on top of the agent's prompt, for this one response only.
    The SDK sends a raw message's `other_data` as the event's fields."""
    block = SCREEN_END_PROMPTS.get(mode)
    if not block:
        return {"type": "response.create"}
    agent = realtime_session._current_agent
    base = getattr(agent, "base_instructions", None) or agent.instructions
    return {
        "type": "response.create",
        "other_data": {"response": {"instructions": block + "\n\n" + base}},
    }


def screen_event_note(mode, enable):
    """conversation.item.create with the system note for entering/leaving
    screen `mode`, or None if there is none."""
    note = SCREEN_EVENT_NOTES.get((mode, enable))
    if not note:
        return None
    return {
        "type": "conversation.item.create",
        "other_data": {
            "item": {
                "type": "message",
                "role": "system",
                "content": [{"type": "input_text", "text": note}],
            }
        },
    }


def screen_reply_events(realtime_session, mode, enable):
    """The raw events for KAION's reply to a screen change: the system note,
    then response.create (with the closing block when leaving)."""
    response = (
        {"type": "response.create"} if enable
        else screen_end_reply_message(realtime_session, mode)
    )
    note = screen_event_note(mode, enable)
    return [note, response] if note else [response]


async def request_mode_reply(session, events=None):
    """Ask the model to speak without a user message (screen opener, or the
    question after leaving a screen). `events` are raw messages sent in
    order; the last one is the response.create."""
    session.awaiting_mode_reply = True
    for message in events or [{"type": "response.create"}]:
        await session.session.model.send_event(
            RealtimeModelSendRawMessage(message=message)
        )


async def handle_screen_mode(session, mode: str, enable: bool):
    """Move the conversation onto or off the KPS screen ("kps_start" /
    "kps_end"). The games events are handled in game_events.py.

    Same socket, provider session and agent: KAION keeps the conversation and
    its prompt; only the screen's block is added to / removed from the top of
    the system prompt (apply_mode_instructions). KAION speaks first both on
    entering a screen (opener) and on leaving it (asks how it went).
    """
    ack = {"type": f"{mode}_started" if enable else f"{mode}_ended"}
    current = current_screen_mode(session)
    target = mode if enable else (None if current == mode else current)
    if target == current:
        # Already there, or leaving a screen that is not the active one.
        await session._send_client_event(ack)
        return

    try:
        # Stop a reply from the previous screen before switching.
        if getattr(session, "response_in_progress", False):
            await handle_client_interrupt(session)

        await apply_mode_instructions(session.session, target)
        _set_screen_mode(session, target)
        logger.info(
            "%s mode %s (session_key=%s)",
            mode.upper(), "started" if enable else "ended", session.session_key,
        )

        await session._send_client_event(ack)

        # KAION speaks first: the new screen's opener, or, after leaving a
        # screen, a question about how it went. If the cancelled reply is
        # still closing, the provider would reject a new response, so it is
        # requested on that reply's response.done instead (events.py).
        events = screen_reply_events(session.session, mode, enable)
        if getattr(session, "response_in_progress", False):
            session.pending_mode_reply = True
            session.pending_mode_reply_events = events
        else:
            session.pending_mode_reply = False
            session.pending_mode_reply_events = None
            await request_mode_reply(session, events)

    except Exception as e:
        logger.exception(
            "%s mode change failed (session_key=%s enable=%s)",
            mode.upper(), session.session_key, enable,
        )
        await session.send_error_event(
            message=f"{mode.upper()} mode change failed",
            code=f"{mode}_mode_failed",
            details=str(e),
        )


async def handle_kps_mode(session, enable: bool):
    """The KPS screen ("kps_start"/"kps_end"); kept for existing callers."""
    await handle_screen_mode(session, "kps", enable)


async def _release_failed_connect(session):
    """The agent could not be started: give the session back right away
    (suspended, so the client can retry the same session_id) instead of
    holding it ACTIVE until this socket finishes closing. The key is then
    forgotten so disconnect() does not close it out."""
    key = session.session_key
    if not key:
        return
    try:
        expires_at = await suspend_session_db(key)
        logger.info(
            "Connect failed, session released for retry until %s (session_key=%s)",
            expires_at.isoformat() if expires_at else None, key,
        )
    except Exception:
        logger.exception("Could not release session after a failed connect (session_key=%s)", key)
        return
    if expires_at is not None:
        session.session_key = None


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

    # A session_id can be connected again while it is suspended, i.e. for
    # RECONNECT_WINDOW_SECONDS after a disconnect; the agent then gets the
    # session's history and no welcome (new_session=False → set_resume).
    claim = await claim_session_for_connect(session.session_key, session.user_id)
    state = claim["state"]

    if state != "new" and state != "resume":
        # Not this connection's session: forget the key, or disconnect()
        # would suspend or close a session another connection holds.
        session.session_key = None
        if state == "expired":
            # Not "session_expired": that code is the provider's 30-minute
            # limit, after which this same session_id CAN be reconnected.
            await session.send_error_event(
                message="Session can no longer be reconnected; start a new session",
                code="session_reconnect_expired",
                fatal=True,
            )
        elif state == "already_active":
            await session.send_error_event(
                message="Session is still connected; retry in a few seconds",
                code="session_still_active",
                details={"retryable": True},
                fatal=True,
            )
        else:
            await session.send_error_event(
                message="Session already exists",
                code="session_already_exists",
                fatal=True,
            )
        return

    session.is_resumed_session = state == "resume"
    if session.is_resumed_session:
        # update_session_tokens overwrites the totals, so continue from them.
        tokens = claim.get("tokens") or {}
        session.input_tokens = tokens.get("input", 0)
        session.output_tokens = tokens.get("output", 0)
        session.total_tokens = tokens.get("total", 0)
        logger.info("Resuming suspended session (session_key=%s user_id=%s)",
                    session.session_key, session.user_id)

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
        await _release_failed_connect(session)
        await session.send_error_event(
            message="Session handshake timed out",
            code="session_timeout",
            fatal=True
        )
        return

    if error:
        await _release_failed_connect(session)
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
        await _release_failed_connect(session)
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
            "type": "init_success",
            "resumed": bool(getattr(session, "is_resumed_session", False)),
        }))
    except Exception:
        pass

    session.is_interrupted = False
    session.event_task = asyncio.create_task(session._process_events())
