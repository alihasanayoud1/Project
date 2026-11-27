"""Agent mode (listening / thinking / speaking), fully driven by the backend.

The client is told which mode the agent is in with an ``agent_mode`` event:

    {"type": "agent_mode", "mode": "listening" | "thinking" | "speaking", "turn_id": <int>}

A normal turn goes  listening -> thinking -> speaking -> listening.

listening  waiting for the user.
thinking   the agent is working on a reply but has not started talking yet:
           the user just stopped speaking (VAD speech_stopped), a model response
           was created, or a tool is running. Also used when a reply's audio has
           finished playing but the agent is not done (a tool call follows, or the
           response is still open), so the user does not see "listening" while
           the agent is about to speak again.
speaking   sent just before the first audio chunk of a reply is forwarded.

Leaving speaking is based on when the client has finished *playing* the audio,
not when the provider finished generating it. Audio is generated faster than
real time, so the backend keeps a model of the client's playback queue: each
forwarded chunk adds its duration to ``playback_ends_at`` (the playback worklet
starts a chunk as soon as it arrives, so the queue starts "now" when it was
empty). When that clock runs out (plus a small margin for network and output
latency) the mode becomes thinking if the agent is still busy, else listening.

An interruption (``audio_interrupted``) stops playback on the client at once,
so listening is sent immediately. The user starting to speak again while the
agent is thinking also returns to listening. A thinking state that is not
resolved within AGENT_MODE_THINKING_MAX_SECONDS (e.g. speech_stopped with
create_response off) falls back to listening.

Everything here runs while holding ``consumer.outbound_event_lock`` (the
``*_locked`` helpers) or takes it itself, so mode events are ordered with the
audio events they describe. The ``on_*`` hooks called from serialize_event
never raise: an exception there would end the session.
"""

import asyncio
import json
import logging
import os
import time

from aiflow.consumers.utils.provider_faults import is_client_gone

logger = logging.getLogger(__name__)

SPEAKING = "speaking"
LISTENING = "listening"
THINKING = "thinking"

OUTPUT_AUDIO_BYTES_PER_SECOND = 48000  # 24 kHz, 16-bit, mono (matches the client player)


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; using default %s", name, raw, default)
        return default


# Extra time after the estimated end of playback before leaving speaking
# (network delivery + browser audio output latency).
LISTENING_MARGIN_SECONDS = _float_env("AGENT_MODE_LISTENING_MARGIN_SECONDS", 0.4)
# While a provider response is still open the agent may still have more to say;
# stay in speaking for at most this long after playback drained.
RESPONSE_HOLD_SECONDS = _float_env("AGENT_MODE_RESPONSE_HOLD_SECONDS", 1.5)
# Safety net: thinking with no reply, no open response and no running tool for
# this long goes back to listening.
THINKING_MAX_SECONDS = _float_env("AGENT_MODE_THINKING_MAX_SECONDS", 20.0)


def init_agent_mode(consumer) -> None:
    consumer.agent_mode = None
    consumer.playback_ends_at = 0.0
    consumer.agent_mode_task = None
    consumer.thinking_task = None


def _b64_audio_seconds(audio_b64) -> float:
    if not audio_b64:
        return 0.0
    padding = 2 if audio_b64.endswith("==") else 1 if audio_b64.endswith("=") else 0
    audio_bytes = len(audio_b64) * 3 // 4 - padding
    return max(audio_bytes, 0) / OUTPUT_AUDIO_BYTES_PER_SECOND


def _tools_running(consumer) -> bool:
    return any((getattr(consumer, "open_tool_calls", None) or {}).values())


def _agent_busy(consumer) -> bool:
    """The agent is still producing this turn's reply."""
    return bool(
        getattr(consumer, "response_in_progress", False)
        or getattr(consumer, "awaiting_mode_reply", False)
        or getattr(consumer, "pending_mode_reply", False)
        or getattr(consumer, "rate_limit_retry_pending", False)
        or _tools_running(consumer)
    )


def _audio_playing(consumer) -> bool:
    return consumer.playback_ends_at + LISTENING_MARGIN_SECONDS > time.monotonic()


def _cancel(task) -> None:
    if task and not task.done() and task is not asyncio.current_task():
        task.cancel()


def _cancel_watcher(consumer) -> None:
    task, consumer.agent_mode_task = consumer.agent_mode_task, None
    _cancel(task)


def _cancel_thinking_timeout(consumer) -> None:
    task, consumer.thinking_task = consumer.thinking_task, None
    _cancel(task)


async def _send_mode_locked(consumer, mode: str) -> None:
    """Send the mode event. Caller holds outbound_event_lock."""
    if consumer.agent_mode == mode:
        return
    consumer.agent_mode = mode
    _cancel_thinking_timeout(consumer)
    if mode == THINKING:
        consumer.thinking_task = asyncio.create_task(_thinking_timeout(consumer))
    logger.info(
        "Agent mode -> %s (session_key=%s turn_id=%s)",
        mode, consumer.session_key, consumer.turn_id,
    )
    await consumer.send(text_data=json.dumps({
        "type": "agent_mode",
        "mode": mode,
        "turn_id": consumer.turn_id,
    }))


async def _run_hook(consumer, name, coro_fn) -> None:
    """Run a mode change under the lock; never raise into serialize_event."""
    try:
        async with consumer.outbound_event_lock:
            await coro_fn()
    except Exception as e:
        if not is_client_gone(e):
            logger.exception(
                "Agent mode hook %s failed (session_key=%s)", name, consumer.session_key,
            )


# ------------------------------------------------------------ outbound path
# Called from RealtimeWebSocketManager._send_client_event, lock already held.

async def on_audio_forwarding_locked(consumer, audio_b64) -> None:
    """An audio chunk is about to be sent to the client."""
    now = time.monotonic()
    consumer.playback_ends_at = max(consumer.playback_ends_at, now) + _b64_audio_seconds(audio_b64)
    consumer.last_audio_forwarded_at = now
    await _send_mode_locked(consumer, SPEAKING)
    task = consumer.agent_mode_task
    if task is None or task.done():
        consumer.agent_mode_task = asyncio.create_task(_speaking_watcher(consumer))


async def on_playback_stopped_locked(consumer) -> None:
    """The client dropped its playback queue (interrupt)."""
    consumer.playback_ends_at = 0.0
    _cancel_watcher(consumer)
    if consumer.agent_mode in (SPEAKING, THINKING):
        await _send_mode_locked(consumer, LISTENING)


# ------------------------------------------------------------ provider events
# Called from serialize_event, lock not held.

async def on_agent_working(consumer, reason: str) -> None:
    """The agent started working on a reply: user stopped talking, a response
    was created or a tool started. Ignored while a reply is still playing (the
    speaking watcher moves to thinking once it ends)."""
    async def apply():
        if consumer.agent_mode == SPEAKING and _audio_playing(consumer):
            return
        _cancel_watcher(consumer)
        if consumer.agent_mode != THINKING:
            logger.debug("Agent thinking (reason=%s session_key=%s)", reason, consumer.session_key)
        await _send_mode_locked(consumer, THINKING)
    await _run_hook(consumer, "working", apply)


async def on_user_speech_started(consumer) -> None:
    """The user started talking while the agent was only thinking."""
    async def apply():
        if consumer.agent_mode == THINKING:
            await _send_mode_locked(consumer, LISTENING)
    await _run_hook(consumer, "speech_started", apply)


async def on_response_done(consumer, response: dict | None) -> None:
    """A response ended. If it produced no audio and nothing follows it (no tool
    call, no pending reply), the agent is done: back to listening."""
    outputs = (response or {}).get("output") or []
    calls_tool = any(
        isinstance(o, dict) and o.get("type") == "function_call" for o in outputs
    )

    async def apply():
        if consumer.agent_mode != THINKING or calls_tool or _agent_busy(consumer):
            return
        await _send_mode_locked(consumer, LISTENING)
    await _run_hook(consumer, "response_done", apply)


# ------------------------------------------------------------ lifecycle

async def send_initial_mode(consumer) -> None:
    """Session is ready: tell the client the starting mode, unless the greeting
    already started (then a mode was sent and must not be overridden)."""
    try:
        async with consumer.outbound_event_lock:
            if consumer.agent_mode is None:
                await _send_mode_locked(consumer, LISTENING)
    except Exception as e:
        if not is_client_gone(e):
            raise
        logger.debug(
            "Initial agent mode not sent, client already gone (session_key=%s)",
            consumer.session_key,
        )


def stop_agent_mode(consumer) -> None:
    """Disconnect: drop pending mode switches."""
    _cancel_watcher(consumer)
    _cancel_thinking_timeout(consumer)


# ------------------------------------------------------------ timers

def _speaking_ends_at(consumer) -> float:
    """Monotonic time at which the agent counts as done speaking."""
    at = consumer.playback_ends_at + LISTENING_MARGIN_SECONDS
    if getattr(consumer, "response_in_progress", False):
        # The reply is still streaming: give it a moment to send more audio
        # before declaring the speech over.
        at = max(at, getattr(consumer, "last_audio_forwarded_at", 0.0) + RESPONSE_HOLD_SECONDS)
    return at


async def _speaking_watcher(consumer) -> None:
    """Leave speaking once the client has played all forwarded audio."""
    try:
        while True:
            wait = _speaking_ends_at(consumer) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            async with consumer.outbound_event_lock:
                # More audio may have been queued while waiting for the lock.
                if _speaking_ends_at(consumer) > time.monotonic():
                    continue
                if consumer.agent_mode_task is asyncio.current_task():
                    consumer.agent_mode_task = None
                if consumer.agent_mode == SPEAKING:
                    await _send_mode_locked(
                        consumer, THINKING if _agent_busy(consumer) else LISTENING,
                    )
                return
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if not is_client_gone(e):
            logger.exception(
                "Agent mode watcher failed (session_key=%s)", consumer.session_key,
            )


async def _thinking_timeout(consumer) -> None:
    """Thinking that never turns into a reply falls back to listening. A long
    tool call or an open response keeps it thinking."""
    try:
        while True:
            await asyncio.sleep(THINKING_MAX_SECONDS)
            async with consumer.outbound_event_lock:
                if consumer.agent_mode != THINKING:
                    return
                if _agent_busy(consumer):
                    continue
                logger.info(
                    "Thinking timed out with no reply, back to listening (session_key=%s)",
                    consumer.session_key,
                )
                await _send_mode_locked(consumer, LISTENING)
                return
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if not is_client_gone(e):
            logger.exception(
                "Thinking timeout failed (session_key=%s)", consumer.session_key,
            )
