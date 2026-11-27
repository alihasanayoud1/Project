import logging
from aiflow.utils import get_pcm_duration
from aiflow.core.database import mark_history_interrupted, save_message
from aiflow.consumers.utils.events import add_voice_turn_steps
from aiflow.consumers.utils.reliability import reliability_store
from aiflow.consumers.utils.provider_faults import is_client_gone
from aiflow.consumers.utils.turn_state import close_steps, save_steps
from agents.realtime.model_inputs import RealtimeModelSendRawMessage

logger = logging.getLogger(__name__)


async def _save_interrupted_turn(save_kwargs, turn_id, steps):
    history_id = None
    try:
        history_id = await save_message(**save_kwargs)
    finally:
        # Keep the step-by-step record even when the History row failed.
        await save_steps(save_kwargs["session_key"], save_kwargs["user_id"], turn_id, steps, history_id)

async def _notify(session, payload):
    try:
        await session._send_client_event(payload)
    except Exception as e:
        if not is_client_gone(e):
            logger.exception(
                "interrupt: failed to notify client (session_key=%s type=%s)",
                session.session_key, payload.get("type"),
            )


async def handle_client_interrupt(session):
    """The user stopped playback (client sent "interrupted").

    Stop forwarding the interrupted response immediately, then cancel generation
    at the provider. Audio already generated remains available for persistence.
    """
    last = getattr(session, "last_finalized_turn", None)
    # agent_end sets last_finalized_turn and only advances turn_id a moment
    # later (the save itself runs in the background), so a matching turn_id
    # means the current turn is already finalizing.
    finalizing = last is not None and last["turn_id"] == session.turn_id
    active_turn = (
        bool(session.audio_chunks)
        or getattr(session, "response_in_progress", False)
        or session.input_text not in ("", "start_converation")
    )
    response_streaming = (
        not finalizing
        and active_turn
    )
    logger.info(
        "Client interrupt (session_key=%s turn_id=%s response_id=%s "
        "response_in_progress=%s response_streaming=%s)",
        session.session_key,
        session.turn_id,
        getattr(session, "current_response_id", None),
        getattr(session, "response_in_progress", False),
        response_streaming,
    )
    # Also latch suppression when the response has already finalized: audio
    # events may still be queued for delivery while the client is playing them.
    current_response_id = getattr(session, "current_response_id", None)
    if response_streaming or current_response_id is not None:
        session.suppress_interrupted_audio = True
        session.interrupted_response_id = current_response_id
    if response_streaming:
        # Suppress every remaining audio chunk from this response before sending
        # the acknowledgement to the client.
        session.current_turn_interrupted = True

    await _notify(session, {"type": "audio_interrupted"})

    if response_streaming:
        if getattr(session, "response_in_progress", False):
            try:
                await session.session.model.send_event(
                    RealtimeModelSendRawMessage(
                        message={"type": "response.cancel"}
                    )
                )
            except Exception:
                logger.exception(
                    "Failed cancelling interrupted response "
                    "(session_key=%s response_id=%s)",
                    session.session_key,
                    getattr(session, "current_response_id", None),
                )
        return

    # The reply finished streaming and its turn is already finalized; the client
    # was still playing it from its buffer. Flag that saved turn instead.
    # While finalizing, input_text is still that turn's own question.
    user_spoke_since = not finalizing and session.input_text not in ("", "start_converation")
    if not last or last["interrupted"] or user_spoke_since:
        return

    last["interrupted"] = True
    if finalizing:
        session.current_turn_interrupted = True

    if last.get("turn_end_sent"):
        await _notify(
            session,
            {
                "type": "turn_ended",
                "turn_id": last["turn_id"],
                "interrupted": True,
            },
        )

    if session.session_key:
        await reliability_store.incr_metric(session.session_key, "turns_interrupted")
    # history_id is None while agent_end is still saving; it marks the row then.
    if last["history_id"]:
        await mark_history_interrupted(last["history_id"])


async def force_end_turn(session, wait_for_audio_end=False):
    # wait_for_audio_end=True: the client tapped stop.
    # False: provider transport reset, finalize the in-flight turn now.
    if wait_for_audio_end:
        await handle_client_interrupt(session)
        return
    await finalize_interrupted_turn(session, send_interrupted=True)


async def save_open_turn_on_disconnect(session):
    """The socket closed mid-turn: save what the user said (and any partial
    reply) instead of dropping it with the connection.

    Only when the user actually said something or a reply had started; mic
    audio alone (silence between turns) is not a turn. Skipped while the turn
    is already being finalized by agent_end, which saves it itself.
    """
    has_speech = bool(
        (session.input_text and session.input_text != "start_converation")
        or session.output_text
    )
    if not has_speech:
        return
    last = getattr(session, "last_finalized_turn", None)
    if last is not None and last["turn_id"] == session.turn_id:
        return
    logger.info(
        "Saving open turn on disconnect (session_key=%s turn_id=%s has_reply=%s)",
        session.session_key, session.turn_id, bool(session.output_text),
    )
    await finalize_interrupted_turn(session, action="disconnected_turn")


async def finalize_interrupted_turn(session, send_interrupted=False, action="interrupted_turn"):
    has_content = bool(
        (session.input_text and session.input_text != "start_converation")
        or session.output_text
        or session.audio_chunks_input
        or session.audio_chunks
    )
    if has_content and session.session_key:
        lock_ok = await reliability_store.acquire_finalize_lock(session.session_key, session.turn_id, "interrupt")
        if not lock_ok:
            return
        finalized = await reliability_store.mark_turn_finalized(session.session_key, session.turn_id, "interrupt")
        if not finalized:
            return

    pcm_data = b"".join(session.audio_chunks_input)
    user_audio_length = 0
    clean_audio = b""

    # Keep audio_chunks_input a list — handle_audio appends to it at every await
    # below, and rebinding it to bytes makes those appends raise.
    # Saved as received (no silence trimming), so the stored recording
    # reflects what actually reached the server.
    if pcm_data:
        clean_audio = pcm_data
        user_audio_length = get_pcm_duration(clean_audio, sample_rate=24000)

    payloads = []
    if send_interrupted:
        payloads.append({"type": "audio_interrupted"})
    payloads.append(
        {
            "type": "turn_ended",
            "turn_id": session.turn_id,
            "input_text": (
                "" if session.input_text == "start_converation" else session.input_text
            ),
            "output_text": session.output_text,
            "interrupted": True,
            "is_harmful": bool(session.harmful_result),
            "chunk_metrics": {
                "received": session.chunk_received_count,
                "forwarded": session.chunk_forwarded_count,
                "dropped": session.chunk_dropped_count,
            },
        }
    )

    # Deliver the final transcript before queuing persistence.
    for payload in payloads:
        try:
            await session._send_client_event(payload)
        except Exception as e:
            if not is_client_gone(e):
                logger.exception(
                    "force_end_turn: failed to notify client (session_key=%s)",
                    session.session_key,
                )
            break

    if has_content:
        add_voice_turn_steps(session)
        session.track_pending_save(
            _save_interrupted_turn(
                dict(
                    user_id=session.user_id,
                    session_key=session.client_session_id,
                    question=session.input_text,
                    answer=session.output_text,
                    user_audio=clean_audio if clean_audio else None,
                    assistant_audio=b"".join(session.audio_chunks) if session.audio_chunks else None,
                    user_audio_length=user_audio_length,
                    action=action,
                    recommendation_result=session.recommendation,
                    harmful_result=session.harmful_result,
                    interrupted=True,
                    message_is_harmful=False,
                    answer_id=None,
                    guardrail_id=None,
                    agent_name=session.current_agent,
                    start_gettoknowyou=session.start_gettoknowyou,
                    finish_gettoknowyou=session.finish_gettoknowyou,
                ),
                session.turn_id,
                close_steps(list(session.turn_steps), interrupted=True),
            )
        )

    if session.session_key:
        await reliability_store.incr_metric(session.session_key, "turns_interrupted")
        await reliability_store.incr_metric(session.session_key, "chunks_received", session.chunk_received_count)
        await reliability_store.incr_metric(session.session_key, "chunks_dropped", session.chunk_dropped_count)
        await reliability_store.clear_turn_state(session.session_key, session.turn_id)

    session.input_text = ""
    session.output_text = ""
    session.turn_steps = []
    session.bot_step = None
    session.open_tool_calls = {}
    session.audio_chunks = []
    session.audio_chunks_input = []
    session.recommendation = {}
    session.harmful_result = {}
    session.is_interrupted = False
    session.session_time = 0
    if session.session_key:
        session.turn_id = await reliability_store.next_turn_id(session.session_key)
    else:
        session.turn_id += 1
    session.chunk_received_count = 0
    session.chunk_forwarded_count = 0
    session.chunk_dropped_count = 0
    session.current_turn_interrupted = False