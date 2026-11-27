import asyncio
import base64
import json
import logging
import time
import uuid
from typing import Any

from asgiref.sync import sync_to_async
from agents.realtime import RealtimeSessionEvent
from agents.realtime.model_inputs import RealtimeModelSendRawMessage
import os
from aiflow.consumers.utils.reliability import reliability_store
from aiflow.consumers.utils.rate_limit_retry import (
    cancel_rate_limit_retry,
    handle_response_done as handle_rate_limited_response,
)
from aiflow.consumers.utils.agent_mode import (
    on_agent_working,
    on_response_done,
    on_user_speech_started,
)
from aiflow.consumers.utils.turn_state import (
    HIDDEN_INPUTS,
    add_bot_text,
    add_tool_call,
    add_tool_output,
    apply_tool_output,
    finalize_turn,
)
from aiflow.core.database import create_log
from aiflow.core.managers.prompt_fallback import is_instructions_too_long
from aiflow.core.database.history import mark_history_transcript_failed, update_history_transcript
from aiflow.core.database.messages import new_step
from aiflow.core.database.tokens import save_response_token_usage_async
from aiflow.models import ChatMessageType
from aiflow.tasks.retranscribe import enqueue_retranscribe
from aiflow.utils import get_pcm_duration
GPT_MODEL= os.getenv("GPT_MODEL")
logger = logging.getLogger(__name__)


def _float_env(name: str, default: float) -> float:
    """Blank or unset gives default. Unparsable logs a WARNING naming the variable and gives default."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        logger.warning("%s=%r is not a number; using default %s", name, raw, default)
        return default


TRANSCRIPT_TIMEOUT_SECONDS = _float_env("TRANSCRIPT_TIMEOUT_SECONDS", 8.0)
START_SENTINEL = "start_converation"
OUTPUT_AUDIO_BYTES_PER_SECOND = 48000  # 24 kHz, 16-bit, mono
FAREWELL_PLAYBACK_MARGIN_SECONDS = 0.5
FAREWELL_MAX_WAIT_SECONDS = 20.0
_AUDIO_COMMITTED = "input_audio_buffer.committed"
_TRANSCRIPT_COMPLETED = "conversation.item.input_audio_transcription.completed"
_TRANSCRIPT_FAILED = "conversation.item.input_audio_transcription.failed"
_UNRESOLVED_STATUSES = ("pending", "failed")


def join_transcripts(item_ids, texts: dict) -> str:
    """Non-blank transcripts of item_ids in the given order, one space apart."""
    parts = [(texts.get(item_id) or "").strip() for item_id in item_ids]
    return " ".join(part for part in parts if part)


def compute_turn_transcript(item_ids, texts: dict, failed: set) -> tuple[str, str | None]:
    """(user_text, transcript_status) for a turn's audio items. Pure.

    None when the turn has no audio items. Otherwise:
      pending  some item has no transcript and has not failed
      failed   some item failed (the row is re-transcribed from its audio)
      provider the transcripts arrived and the joined text is non-blank
      empty    every item arrived and the joined text is blank
    """
    if not item_ids:
        return "", None
    user_text = join_transcripts(item_ids, texts)
    if any(item_id not in texts and item_id not in failed for item_id in item_ids):
        return user_text, "pending"
    if any(item_id in failed for item_id in item_ids):
        return user_text, "failed"
    return user_text, "provider" if user_text else "empty"


class TranscriptTracker:
    """Per-session map from provider audio item_id to its transcript. No I/O.

    open_item_ids: items of the turn in flight, in commit order.
    claimed: items handed to the save path whose History row is not bound yet.
    item_row / row_items: items already saved, so a late transcript can patch the row.
    """

    def __init__(self) -> None:
        self.open_item_ids: list[str] = []
        self.claimed: set[str] = set()
        self.texts: dict[str, str] = {}
        self.failed: set[str] = set()
        self.item_row: dict[str, int] = {}
        self.row_items: dict[int, list[str]] = {}
        # Saved items whose row mapping a provider swap dropped. A late event for one is
        # ignored: its row is already saved (offline re-transcription fills it), and
        # reopening it would save the same words again with the next turn.
        self.retired: set[str] = set()

    def on_committed(self, item_id: str) -> None:
        if (
            item_id in self.item_row
            or item_id in self.claimed
            or item_id in self.open_item_ids
            or item_id in self.retired
        ):
            return
        self.open_item_ids.append(item_id)

    def on_transcript(self, item_id: str, transcript: str) -> int | None:
        """Store a completed transcript. Returns the History id if the item's row is already saved."""
        if item_id in self.retired:
            return None
        self.texts[item_id] = transcript
        self.failed.discard(item_id)
        return self._route(item_id)

    def on_failed(self, item_id: str) -> int | None:
        if item_id in self.retired:
            return None
        if item_id not in self.texts:
            self.failed.add(item_id)
        return self._route(item_id)

    def _route(self, item_id: str) -> int | None:
        row_id = self.item_row.get(item_id)
        if row_id is None and item_id not in self.claimed and item_id not in self.open_item_ids:
            self.open_item_ids.append(item_id)
        return row_id

    def open_text(self) -> str:
        return join_transcripts(self.open_item_ids, self.texts)

    def take_turn(self) -> list[str]:
        """Hand the open turn's items to the save path and start a new open turn."""
        item_ids, self.open_item_ids = self.open_item_ids, []
        self.claimed.update(item_ids)
        return item_ids

    def release(self, item_ids) -> None:
        """The save did not happen: reopen these items at the front of the open turn.

        Their texts are kept, so the next turn includes them. Items already open are skipped.
        """
        item_ids = list(dict.fromkeys(item_ids))
        self.claimed.difference_update(item_ids)
        reopened = [item_id for item_id in item_ids if item_id not in self.open_item_ids]
        self.open_item_ids = reopened + self.open_item_ids

    def bind(self, history_id: int, item_ids) -> None:
        self.claimed.difference_update(item_ids)
        self.row_items[history_id] = list(item_ids)
        for item_id in item_ids:
            self.item_row[item_id] = history_id

    def status_of(self, item_ids) -> tuple[str, str | None]:
        return compute_turn_transcript(item_ids, self.texts, self.failed)

    def reset_provider_mappings(self) -> None:
        """The provider session was replaced but turns are still in flight.

        Clears only the saved-row mappings (item_row, row_items) and the texts/failed
        entries of items that are neither open nor claimed. Open and claimed items keep
        their texts, so the in-flight turns still save their transcripts.
        """
        keep = set(self.open_item_ids) | self.claimed
        self.texts = {item_id: text for item_id, text in self.texts.items() if item_id in keep}
        self.failed = {item_id for item_id in self.failed if item_id in keep}
        self.retired.update(self.item_row)
        self.item_row = {}
        self.row_items = {}


def _tracker(session) -> TranscriptTracker:
    tracker = getattr(session, "transcript_tracker", None)
    if tracker is None:
        tracker = TranscriptTracker()
        session.transcript_tracker = tracker
    return tracker


def take_turn_for_save(session, legacy_question: str) -> tuple[str, list[str], str | None]:
    """(question, user_item_ids, transcript_status) for the turn being saved.

    Call before the first await of the save so no new commit joins this turn.
    A turn with no audio items keeps the legacy question (the start sentinel or "").
    """
    tracker = _tracker(session)
    item_ids = tracker.take_turn()
    if not item_ids:
        return legacy_question, [], None
    user_text, status = tracker.status_of(item_ids)
    return user_text, item_ids, status


async def _track_transcript_event(session, server_event: dict) -> None:
    """Route commit, transcript and transcript-failure events. Never raises."""
    server_type = server_event.get("type")
    if server_type not in (_AUDIO_COMMITTED, _TRANSCRIPT_COMPLETED, _TRANSCRIPT_FAILED):
        return
    try:
        tracker = _tracker(session)
        item_id = server_event.get("item_id")
        if server_type == _AUDIO_COMMITTED:
            if item_id:
                tracker.on_committed(item_id)
            return
        if not item_id:
            logger.warning("%s without item_id (session_key=%s)", server_type, session.session_key)
            return

        if server_type == _TRANSCRIPT_COMPLETED:
            transcript = server_event.get("transcript") or ""
            row_id = tracker.on_transcript(item_id, transcript)
            if row_id is None:
                # Still the start sentinel: the hello turn is not finished, so its
                # row keeps the sentinel. The transcript waits for the next turn.
                if session.input_text != START_SENTINEL:
                    session.input_text = tracker.open_text()
                return
            await _patch_late_transcript(session, row_id)
            return

        row_id = tracker.on_failed(item_id)
        if row_id is not None:
            await _mark_late_failure(session, row_id)
    except Exception:
        logger.exception(
            "Failed tracking input transcription event (session_key=%s type=%s)",
            session.session_key, server_type,
        )


async def _patch_late_transcript(session, history_id: int) -> None:
    tracker = _tracker(session)
    user_text, status = tracker.status_of(tracker.row_items.get(history_id, []))
    updated = await sync_to_async(update_history_transcript)(
        history_id, user_text, status, from_provider=True,
    )
    logger.info(
        "Late transcript for saved turn (history_id=%s status=%s updated=%s session_key=%s)",
        history_id, status, updated, session.session_key,
    )


async def _mark_late_failure(session, history_id: int) -> None:
    updated = await sync_to_async(mark_history_transcript_failed)(history_id)
    logger.warning(
        "Transcription failed for saved turn (history_id=%s updated=%s session_key=%s)",
        history_id, updated, session.session_key,
    )
    if updated:
        await sync_to_async(enqueue_retranscribe)(history_id)


async def _bind_saved_turn(session, history_id, item_ids, saved_status) -> None:
    """After save_message: bind the items to the row, reconcile transcripts that
    landed during the save, and queue re-transcription when the row needs it.
    Never raises (the turn is already saved)."""
    tracker = _tracker(session)
    if not history_id:
        tracker.release(item_ids)
        return
    try:
        tracker.bind(history_id, item_ids)
        if not item_ids:
            if saved_status in _UNRESOLVED_STATUSES:
                # No provider item can resolve it (TR-8 held hello audio): re-transcribe now.
                await sync_to_async(enqueue_retranscribe)(history_id)
            return
        user_text, status = tracker.status_of(item_ids)
        if saved_status in _UNRESOLVED_STATUSES and status != saved_status:
            await sync_to_async(update_history_transcript)(
                history_id, user_text, status, from_provider=True,
            )
        if status == "failed":
            await sync_to_async(enqueue_retranscribe)(history_id)
        elif status == "pending":
            await sync_to_async(enqueue_retranscribe)(history_id, TRANSCRIPT_TIMEOUT_SECONDS)
    except Exception:
        logger.exception(
            "Failed binding transcript state to saved turn (history_id=%s session_key=%s)",
            history_id, session.session_key,
        )


async def _release_failed_turn(session, item_ids) -> None:
    _tracker(session).release(item_ids)


# ------------------------------------------------------------ turn timing

def _log_response_end(session, response) -> None:
    """Log why a provider response ended, so a reply that finishes without audio
    can be told apart: cancelled (and by whom), failed, incomplete or empty.
    Never raises: serialize_event treats any exception as fatal."""
    try:
        response = response if isinstance(response, dict) else {}
        details = response.get("status_details")
        details = details if isinstance(details, dict) else {}
        error = details.get("error")
        error = error if isinstance(error, dict) else {}
        outputs = response.get("output")
        outputs = outputs if isinstance(outputs, list) else []
        usage = response.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        logger.info(
            "Response ended (session_key=%s turn_id=%s response_id=%s status=%s "
            "reason=%s error_code=%s output_types=%s output_tokens=%s)",
            getattr(session, "session_key", None),
            getattr(session, "turn_id", None),
            response.get("id"),
            response.get("status"),
            details.get("reason"),
            error.get("code"),
            [item.get("type") for item in outputs if isinstance(item, dict)],
            usage.get("output_tokens"),
        )
    except Exception:
        logger.debug("Response end logging failed", exc_info=True)


def _log_turn_timing(session, stage, tool=None):
    """Log a turn stage and the time since the previous one, so a pause can be
    split into speech end, model rounds, tool time and time to first audio."""
    now = time.monotonic()
    previous = getattr(session, "timing_last_at", None)
    session.timing_last_at = now
    logger.info(
        "Turn timing (session_key=%s turn_id=%s stage=%s tool=%s since_previous_ms=%s)",
        getattr(session, "session_key", None),
        getattr(session, "turn_id", None),
        stage,
        tool,
        None if previous is None else round((now - previous) * 1000),
    )

def _start_tool_call(session, tool_name):
    call_id = f"rt_{uuid.uuid4().hex[:12]}"
    session.open_tool_calls.setdefault(tool_name, []).append(call_id)
    return call_id


def _end_tool_call(session, tool_name):
    pending = session.open_tool_calls.get(tool_name)
    return pending.pop(0) if pending else ""


def add_voice_turn_steps(session):
    """A voice turn's words are known only at its end (the user's from the
    transcript, KAION's from response.done), so they are added then: the
    user message before the turn's tool calls, the reply after them."""
    steps = session.turn_steps
    # Idempotent: agent_end and an interrupt can both try to finalize a turn.
    has_user = any(s["type"] == ChatMessageType.USER for s in steps)
    has_bot = bool(steps) and steps[-1]["type"] == ChatMessageType.BOT
    if session.input_text not in HIDDEN_INPUTS and not has_user:
        user_step = new_step(ChatMessageType.USER, session.input_text)
        if steps:
            user_step["created_at"] = min(s["created_at"] for s in steps)
        steps.insert(0, user_step)
    if session.output_text and not has_bot:
        session.bot_step = None
        add_bot_text(session, session.output_text)
    session.open_tool_calls = {}


async def _log_provider_diagnostics(session, server_event: dict) -> None:
    """Log provider events that explain silent failures (rejected config,
    failed transcription, the voice/transcription actually applied) to the
    app log and the Log table.
    Never raises: serialize_event treats any exception as fatal."""
    try:
        entry = _build_provider_diagnostics(session, server_event)
        if entry is None:
            return
        name, payload = entry
        await sync_to_async(create_log)(
            session_key=session.client_session_id,
            input_data=payload,
            output_data=None,
            log_type="error_Realtime",
            name=name,
        )
    except Exception:
        logger.debug("Provider diagnostics logging failed", exc_info=True)


def _is_benign_truncate_error(error) -> bool:
    """The SDK's own conversation.item.truncate on barge-in was rejected.

    With server VAD the SDK truncates the interrupted reply at its estimate of
    how far playback got. It has no client playback position, so the estimate
    can overshoot the audio actually generated ("Audio content of 550ms is
    already shorter than 1428ms"). The interruption itself still happens; only
    the trim is skipped, so this is not a failure.
    """
    if not isinstance(error, dict):
        return False
    return (
        error.get("code") == "invalid_value"
        and "is already shorter than" in (error.get("message") or "")
    )


def _is_benign_cancel_race_error(error) -> bool:
    """Our own response.cancel on barge-in lost the race with the provider.

    handle_client_interrupt sends response.cancel when it believes a response
    is still in progress. If the response finished before that message
    arrived, the provider rejects the cancel with
    response_cancel_not_active ("no active response found"). The interrupt
    itself is still handled correctly client-side, so this is not a failure.
    """
    if not isinstance(error, dict):
        return False
    return error.get("code") == "response_cancel_not_active"


def _build_provider_diagnostics(session, server_event: dict):
    """Log the event to the app log and return (log_name, payload) for the
    DB, or None if the event is not a diagnostic one."""
    server_type = server_event.get("type")
    base = {
        "event_type": server_type,
        "session_key": session.session_key,
        "provider_session_id": getattr(session, "provider_session_id", None),
        "turn_id": session.turn_id,
    }

    if server_type == "error":
        error = server_event.get("error", server_event)
        if _is_benign_truncate_error(error):
            logger.warning(
                "Realtime truncate rejected after barge-in (session_key=%s provider_session_id=%s turn_id=%s): %s",
                base["session_key"], base["provider_session_id"], base["turn_id"],
                error.get("message"),
            )
            return "TruncateRejected", {**base, "error": error}
        if _is_benign_cancel_race_error(error):
            logger.warning(
                "Realtime cancel lost the race after barge-in (session_key=%s provider_session_id=%s turn_id=%s): %s",
                base["session_key"], base["provider_session_id"], base["turn_id"],
                error.get("message"),
            )
            return "CancelRaceRejected", {**base, "error": error}
        if is_instructions_too_long(error):
            # The session-start tries move on to a shorter prompt (prompt_fallback).
            logger.warning(
                "Provider refused the session instructions as too long (session_key=%s "
                "provider_session_id=%s turn_id=%s): %s",
                base["session_key"], base["provider_session_id"], base["turn_id"],
                error.get("message") if isinstance(error, dict) else error,
            )
            return "InstructionsTooLong", {**base, "error": error}
        logger.error(
            "Realtime provider error (session_key=%s provider_session_id=%s turn_id=%s): %s",
            base["session_key"], base["provider_session_id"], base["turn_id"],
            json.dumps(error, ensure_ascii=False),
        )
        return "ProviderError", {**base, "error": error}

    if server_type == "conversation.item.input_audio_transcription.failed":
        error = server_event.get("error")
        logger.warning(
            "User transcription failed (session_key=%s provider_session_id=%s turn_id=%s item_id=%s): %s",
            base["session_key"], base["provider_session_id"], base["turn_id"],
            server_event.get("item_id"),
            json.dumps(error, ensure_ascii=False),
        )
        return "TranscriptionFailed", {
            **base, "item_id": server_event.get("item_id"), "error": error,
        }

    if server_type in ("session.created", "session.updated"):
        cfg = server_event.get("session", {}) or {}
        audio = cfg.get("audio") or {}
        audio_in = audio.get("input") or {}
        audio_out = audio.get("output") or {}
        # GA shape (audio.input/output) with fallback to the beta top-level fields.
        applied = {
            "provider_session_id": cfg.get("id"),
            "model": cfg.get("model"),
            "voice": audio_out.get("voice") or cfg.get("voice"),
            "transcription": audio_in.get("transcription") or cfg.get("input_audio_transcription"),
            "input_format": audio_in.get("format") or cfg.get("input_audio_format"),
            "output_format": audio_out.get("format") or cfg.get("output_audio_format"),
        }
        logger.info(
            "Realtime %s (session_key=%s provider_session_id=%s model=%s voice=%s "
            "transcription=%s input_format=%s output_format=%s)",
            server_type, base["session_key"], applied["provider_session_id"],
            applied["model"], applied["voice"],
            json.dumps(applied["transcription"]),
            json.dumps(applied["input_format"]),
            json.dumps(applied["output_format"]),
        )
        return "SessionConfig", {**base, **applied}

    return None


def _farewell_seconds_left(session) -> float:
    """Seconds of the last reply the client has yet to play. Audio is generated
    faster than it plays, so the provider finishes well before the user hears
    the end of the sentence."""
    started_at = getattr(session, "reply_audio_started_at", None)
    if started_at is None:
        return 0.0
    audio_seconds = getattr(session, "reply_audio_bytes", 0) / OUTPUT_AUDIO_BYTES_PER_SECOND
    left = audio_seconds - (time.monotonic() - started_at)
    if left <= 0:
        return 0.0
    return min(left + FAREWELL_PLAYBACK_MARGIN_SECONDS, FAREWELL_MAX_WAIT_SECONDS)


async def _send_end_session(session) -> None:
    """Tell the client to close, once the farewell has played, and stop KAION
    from speaking again.

    The SDK always requests a new model response after a tool returns, so
    end_session is followed by an extra reply. Once ending, every later
    response is cancelled and dropped (see _handle_event_while_ending). That
    has to start now, so the wait runs in its own task."""
    session.pending_end_session = False
    session.end_session_deferred = False
    session.session_ending = True
    delay = _farewell_seconds_left(session)
    if delay:
        session.end_session_task = asyncio.create_task(_deliver_end_session(session, delay))
        return
    await _deliver_end_session(session)


async def _deliver_end_session(session, delay: float = 0.0) -> None:
    if delay:
        await asyncio.sleep(delay)
    logger.info("Sending end_session to client (session_key=%s)", session.session_key)
    try:
        await session.send(json.dumps({
            "type": "end_session",
            "session_id": session.client_session_id,
        }))
    except Exception:
        logger.exception("Failed sending end_session (session_key=%s)", session.session_key)


async def _handle_event_while_ending(session, event) -> None:
    """After end_session was sent: cancel any new reply and forward nothing."""
    if event.type != "raw_model_event" or event.data.type != "raw_server_event":
        return
    server_event = event.data.data
    await _log_provider_diagnostics(session, server_event)
    if server_event.get("type") == "response.created":
        logger.info(
            "Cancelling model reply created after end_session (session_key=%s)",
            session.session_key,
        )
        try:
            await session.session.model.send_event(
                RealtimeModelSendRawMessage(message={"type": "response.cancel"})
            )
        except Exception:
            logger.debug("response.cancel failed after end_session", exc_info=True)


async def serialize_event(session, event: RealtimeSessionEvent) -> dict[str, Any]:
        try:
            # Ending: drop everything except the farewell turn's own agent_end
            # (its transcript was collected before ending, so it still gets saved).
            if getattr(session, "session_ending", False) and not (
                event.type == "agent_end" and session.output_text
            ):
                await _handle_event_while_ending(session, event)
                return None

            base_event: dict[str, Any] = {"type": event.type}
            if event.type in {"agent_start"}:
                session.current_agent = event.agent.name
                print("session.current_agent", session.current_agent)
                base_event["agent"] = event.agent.name

            elif event.type == "handoff":
                base_event["from"] = event.from_agent.name
                base_event["to"] = event.to_agent.name

            elif event.type in {"tool_start", "tool_end"}:
                base_event["tool"] = event.tool.name
                tool_name = event.tool.name
                _log_turn_timing(session, event.type, tool_name)

                if event.type == "tool_start":
                    add_tool_call(
                        session, _start_tool_call(session, tool_name), tool_name,
                        getattr(event, "arguments", None),
                    )
                    await on_agent_working(session, f"tool_start:{tool_name}")

                if event.type == "tool_end":
                    add_tool_output(session, _end_tool_call(session, tool_name), tool_name, event.output)
                    base_event["output"] = str(event.output)
                    if tool_name == "end_session":
                        logger.info("End session tool called")

                        # Tools run async, so the farewell reply may already be
                        # done (and spoken) by now: end right away. Otherwise end
                        # at the agent_end of the reply that speaks the farewell.
                        if (
                            not getattr(session, "response_in_progress", False)
                            and getattr(session, "last_response_spoke", False)
                        ):
                            await _send_end_session(session)
                        else:
                            session.pending_end_session = True

                    replacement = await apply_tool_output(session, tool_name, event.output)
                    if replacement:
                        return replacement

            elif event.type == "audio":
                if getattr(session, "timing_awaiting_first_audio", False):
                    session.timing_awaiting_first_audio = False
                    _log_turn_timing(session, "first_audio")
                try:
                    chunk_data = event.audio.data
                    session.audio_chunks.append(chunk_data)
                    # Keep collecting interrupted audio for storage, but never
                    # serialize chunks from the interrupted provider response.
                    if (
                        getattr(session, "current_turn_interrupted", False)
                        or (
                            getattr(session, "suppress_interrupted_audio", False)
                            and getattr(session, "current_response_id", None)
                            == getattr(session, "interrupted_response_id", None)
                        )
                    ):
                        return None
                    if getattr(session, "reply_audio_started_at", None) is None:
                        session.reply_audio_started_at = time.monotonic()
                    session.reply_audio_bytes = getattr(session, "reply_audio_bytes", 0) + len(chunk_data)
                    base_event["audio"] = base64.b64encode(chunk_data).decode("utf-8")

                except Exception:
                    base_event["audio"] = None

            elif event.type == "audio_interrupted":
                session.suppress_interrupted_audio = True
                session.interrupted_response_id = getattr(
                    session, "current_response_id", None
                )
                base_event["info"] = "audio_interrupted"

            elif event.type == "audio_end":
                pass

            elif event.type == "raw_model_event":
                m = event.data
                if m.type == "raw_server_event":
                    server_event = m.data
                    server_type = server_event["type"]
                    await _log_provider_diagnostics(session, server_event)
                    if server_type in ("session.created", "session.updated"):
                        sid = server_event.get("session", {}).get("id")
                        if sid:
                            previous_sid = getattr(session, "provider_session_id", None)
                            if previous_sid and sid != previous_sid:
                                _tracker(session).reset_provider_mappings()
                            session.provider_session_id = sid

                    if server_type in (_AUDIO_COMMITTED, _TRANSCRIPT_COMPLETED, _TRANSCRIPT_FAILED):
                        await _track_transcript_event(session, server_event)
                    if server_type == "input_audio_buffer.speech_started":
                        _log_turn_timing(session, "speech_started")
                        # The user's new input replaces a reply we were retrying.
                        # The failure count is kept so repeated rate limits
                        # still end in the "busy" message, not silence.
                        cancel_rate_limit_retry(
                            session, "user_speech_started", keep_budget=True,
                        )
                        # The user answers: a "how did the game go?" is no
                        # longer waiting (game_events.py).
                        session.game_question_open = False
                        await on_user_speech_started(session)

                    if server_type == "input_audio_buffer.speech_stopped":
                        _log_turn_timing(session, "speech_stopped")
                        await on_agent_working(session, "speech_stopped")

                    if server_type == "conversation.item.input_audio_transcription.completed":
                        transcript = server_event.get("transcript") or ""
                        if session.input_text == "start_converation":
                            session.input_text = transcript
                        else:
                            session.input_text += transcript

                    if server_type == "response.created":
                        _log_turn_timing(session, "response_created")
                        session.timing_awaiting_first_audio = True
                        session.reply_audio_started_at = None
                        session.reply_audio_bytes = 0
                        response = server_event.get("response") or {}
                        response_id = response.get("id")
                        if getattr(session, "suppress_interrupted_audio", False):
                            interrupted_response_id = getattr(
                                session, "interrupted_response_id", None
                            )
                            if interrupted_response_id is None:
                                # The interrupt may arrive before response.created
                                # has been processed. Treat this first response as
                                # the interrupted one rather than unmuting it.
                                session.interrupted_response_id = response_id
                            elif (
                                response_id
                                and response_id != interrupted_response_id
                            ):
                                session.suppress_interrupted_audio = False
                                session.interrupted_response_id = None
                        session.current_response_id = response_id
                        session.response_in_progress = True
                        response_idle_event = getattr(
                            session, "response_idle_event", None
                        )
                        if response_idle_event is not None:
                            response_idle_event.clear()
                        if getattr(session, "awaiting_mode_reply", False):
                            # The opener for a new mode (KPS) is a fresh reply:
                            # the interrupt that cancelled the previous mode's
                            # reply must not mute it.
                            session.awaiting_mode_reply = False
                            session.current_turn_interrupted = False
                        await on_agent_working(session, "response_created")

                    if server_type == "response.done":
                        _log_turn_timing(session, "response_done")
                        _log_response_end(session, server_event.get("response"))
                        session.response_in_progress = False
                        # Before the agent mode update below: a rate-limited
                        # reply is retried and keeps the agent "thinking".
                        await handle_rate_limited_response(
                            session, server_event.get("response")
                        )
                        # A KPS-mode switch cancelled the reply that just
                        # ended; now KAION can open in the new mode.
                        # A screen switch cancelled the reply that just
                        # ended; now KAION can open the new screen, or ask
                        # how the screen it left went.
                        if getattr(session, "pending_mode_reply", False):
                            session.pending_mode_reply = False
                            mode_events = getattr(
                                session, "pending_mode_reply_events", None
                            ) or [{"type": "response.create"}]
                            session.pending_mode_reply_events = None
                            try:
                                session.awaiting_mode_reply = True
                                for message in mode_events:
                                    await session.session.model.send_event(
                                        RealtimeModelSendRawMessage(message=message)
                                    )
                            except Exception:
                                response_idle_event = getattr(
                                    session, "response_idle_event", None
                                )
                                if response_idle_event is not None:
                                    response_idle_event.set()
                                logger.warning(
                                    "Failed requesting KPS opener (session_key=%s)",
                                    session.session_key, exc_info=True,
                                )
                        else:
                            response_idle_event = getattr(
                                session, "response_idle_event", None
                            )
                            if response_idle_event is not None:
                                response_idle_event.set()
                        response = server_event.get("response", {})
                        if response.get("id"):
                            session.current_response_id = response["id"]
                        outputs = response.get("output", [])
                        usage = response.get("usage", {})
                        session.last_response_spoke = any(
                            content.get("type") == "output_audio" and content.get("transcript")
                            for output in outputs if output.get("type") == "message"
                            for content in output.get("content", [])
                        )

                        try:

                            await save_response_token_usage_async(
                                stage="realtime chat",
                                model_name=GPT_MODEL,
                                response=response,
                            )
                        except Exception as e:
                            logger.warning(f"Failed to save token usage: {e}")
                        
                        # Update usage safely
                        session.input_tokens = (session.input_tokens or 0) + usage.get("input_tokens", 0)
                        session.output_tokens = (session.output_tokens or 0) + usage.get("output_tokens", 0)
                        session.total_tokens = (session.total_tokens or 0) + usage.get("total_tokens", 0)

                        # Extract output audio transcripts
                        for output in outputs:
                            if output.get("type") != "message":
                                continue

                            for content in output.get("content", []):
                                if content.get("type") == "output_audio":
                                    session.output_text = (session.output_text or "") + content.get("transcript", "")

                        # A response with no audio and nothing after it ends
                        # the thinking state.
                        await on_response_done(session, response)
                return
            
            elif event.type == "error":
                error = getattr(event, "error", None)
                realtime_session = getattr(session, "session", None)
                if (
                    is_instructions_too_long(error)
                    and getattr(realtime_session, "handled_prompt_errors", 0) > 0
                ):
                    # A refused session-start try that was already retried with a
                    # shorter prompt: not an error for the client.
                    realtime_session.handled_prompt_errors -= 1
                    logger.info(
                        "Dropped the error of a retried prompt try (session_key=%s)",
                        session.session_key,
                    )
                    return None
                base_event["error"] = str(error) if hasattr(event, "error") else "Unknown error"
                logger.warning(
                    "Realtime session error event (session_key=%s turn_id=%s): %s",
                    session.session_key, session.turn_id, base_event["error"],
                )

            elif event.type == "agent_end":
                if not (
                    session.output_text
                    and session.user_id
                    and session.client_session_id
                ):
                    # Nothing to finalize (e.g. the model called end_session
                    # without speaking). The farewell then comes in the follow-up
                    # reply the SDK triggers, so wait for it instead of closing
                    # mid-speech -- but never wait more than one extra reply.
                    if getattr(session, "pending_end_session", False):
                        if getattr(session, "end_session_deferred", False):
                            await _send_end_session(session)
                        else:
                            session.end_session_deferred = True
                            logger.info(
                                "end_session deferred until the farewell is spoken (session_key=%s)",
                                session.session_key,
                            )
                    return

                # Saved as received (no silence trimming), so the stored
                # recording reflects what actually reached the server.
                clean_audio = b"".join(session.audio_chunks_input)

                user_audio_length = get_pcm_duration(
                    clean_audio,
                    sample_rate=24000,
                )

                question, item_ids, transcript_status = take_turn_for_save(session, session.input_text)
                session.input_text = question

                add_voice_turn_steps(session)

                # Sends turn_ended, saves the turn (History + ChatMessage
                # steps) in the background and moves on to the next turn.
                finalized = await finalize_turn(
                    session,
                    user_audio=clean_audio if clean_audio else None,
                    user_audio_length=user_audio_length,
                    assistant_audio=(
                        b"".join(session.audio_chunks)
                        if session.audio_chunks
                        else None
                    ),
                    event_extra={
                        "chunk_metrics": {
                            "received": session.chunk_received_count,
                            "forwarded": session.chunk_forwarded_count,
                            "dropped": session.chunk_dropped_count,
                        },
                    },
                    user_item_ids=item_ids or None,
                    transcript_status=transcript_status,
                    on_saved=lambda history_id: _bind_saved_turn(session, history_id, item_ids, transcript_status),
                    on_failed=lambda: _release_failed_turn(session, item_ids),
                )
                if not finalized:
                    _tracker(session).release(item_ids)
                    return

                if session.session_key:
                    await reliability_store.incr_metric(
                        session.session_key,
                        "chunks_received",
                        session.chunk_received_count
                    )

                    await reliability_store.incr_metric(
                        session.session_key,
                        "chunks_dropped",
                        session.chunk_dropped_count
                    )

                session.chunk_received_count = 0
                session.chunk_forwarded_count = 0
                session.chunk_dropped_count = 0

                if getattr(session, "pending_emotion_signal", None):
                    signal = session.pending_emotion_signal
                    session.pending_emotion_signal = None

                if getattr(session, "pending_end_session", False):
                    await _send_end_session(session)
                    return None

                return None

            elif event.type == "input_audio_timeout_triggered":
                base_event["info"] = "input_audio_timeout_triggered"

            else:
                return 

            return base_event if base_event else None

        except Exception as e:
            logger.warning(f"Error in serialize: {e}")
            await session.send_error_event(
                message=f"Error in serialize {e}",
                code="error_in_serialize",
                details=str(e),
                fatal=True,
            )