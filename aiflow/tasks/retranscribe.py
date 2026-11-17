"""Offline re-transcription of a turn's saved user audio.

Used when the Realtime API's own input transcription failed or did not arrive
in time. The task only touches History rows that are still unresolved
(transcript_status pending or failed). A late provider transcript replaces an
offline result (update_history_transcript from_provider=True); it never replaces a
final provider transcript.

Two backends (OFFLINE_TRANSCRIPTION_BACKEND):
- realtime (default): a short Realtime session on the app's own endpoint transcribes
  the saved audio with the same transcription model as the live chat. No model reply.
  Works with the current Azure resource, whose transcription model only runs inside a
  Realtime session (live check 14 Oct).
- file: the audio/transcriptions endpoint with OFFLINE_TRANSCRIPTION_DEPLOYMENT. Needs a
  deployment that supports file transcription (whisper, gpt-4o-transcribe).
Only rows saved from now on are queued (events.py); old rows are never re-transcribed.
"""
import asyncio
import base64
import io
import json
import logging
import os
import time
import wave

import websockets
from asgiref.sync import sync_to_async
from celery import shared_task
from openai import APIConnectionError, APITimeoutError, AzureOpenAI, InternalServerError, RateLimitError

from aiflow.core.database.history import (
    UNRESOLVED_TRANSCRIPT_STATUSES,
    count_unresolved_transcripts,
    mark_history_transcript_unrecoverable,
    update_history_transcript,
)
from aiflow.core.managers.files import download_voice
from aiflow.models import History

logger = logging.getLogger(__name__)

TRANSCRIPTION_LANGUAGE = os.environ.get("TRANSCRIPTION_LANGUAGE", "en")
TRANSCRIPTION_PROMPT = os.environ.get("TRANSCRIPTION_PROMPT", "Transcribe this audio accurately in english ONLY")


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


def offline_retranscribe_enabled() -> bool:
    """OFFLINE_RETRANSCRIBE_ENABLED, default true. Blank or unset gives true."""
    raw = os.getenv("OFFLINE_RETRANSCRIBE_ENABLED", "").strip().lower()
    if not raw:
        return True
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    logger.warning("OFFLINE_RETRANSCRIBE_ENABLED=%r is not a boolean; using default true", raw)
    return True


def _stt_timeout_seconds() -> float:
    return _float_env("OFFLINE_STT_TIMEOUT_SECONDS", 30.0)


def _close_wait_seconds() -> float:
    return _float_env("CLOSE_RETRANSCRIBE_TIMEOUT_SECONDS", 10.0)


def offline_transcription_backend() -> str:
    """OFFLINE_TRANSCRIPTION_BACKEND: realtime (default) or file. Unknown values warn and use realtime."""
    raw = os.getenv("OFFLINE_TRANSCRIPTION_BACKEND", "").strip().lower()
    if raw in ("", "realtime"):
        return "realtime"
    if raw == "file":
        return "file"
    logger.warning("OFFLINE_TRANSCRIPTION_BACKEND=%r is not realtime or file; using realtime", raw)
    return "realtime"


class RealtimeTranscriptionError(Exception):
    """The Realtime session refused the request or reported a failed transcription. Not retried."""


class RealtimeTransportError(Exception):
    """Connection dropped or timed out before a transcript arrived. Retried."""


REALTIME_AUDIO_RATE = 24000  # Hz; the saved user audio is PCM16 mono at this rate (pcm_to_wav).
_APPEND_CHUNK_BYTES = REALTIME_AUDIO_RATE * 2  # 1 s of PCM16 mono per append event.


def _pcm_from_wav(audio: bytes) -> bytes:
    """Raw PCM16 mono 24 kHz from the saved WAV. Raises RealtimeTranscriptionError on another format."""
    with wave.open(io.BytesIO(audio), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, REALTIME_AUDIO_RATE):
            raise RealtimeTranscriptionError(
                f"unsupported audio: channels={wav.getnchannels()} width={wav.getsampwidth()} "
                f"rate={wav.getframerate()}"
            )
        return wav.readframes(wav.getnframes())


async def _realtime_transcribe(pcm: bytes, timeout: float) -> str:
    """Transcribe one clip in a Realtime session: no turn detection, one manual commit, no reply."""
    url = os.getenv("AZURE_ENDPOINT")
    key = os.getenv("AZURE_OPENAI_KEY")
    if not (url and key):
        raise RealtimeTranscriptionError("AZURE_ENDPOINT and AZURE_OPENAI_KEY are required")
    session = {
        "type": "realtime",
        "output_modalities": ["text"],
        "audio": {"input": {
            "format": {"type": "audio/pcm", "rate": REALTIME_AUDIO_RATE},
            "transcription": {
                "model": os.getenv("TRANSCRIPTION_MODEL", "whisper-1"),
                "language": TRANSCRIPTION_LANGUAGE,
            },
            # No turn detection: the clip is committed once, so it is one item and no reply is made.
            "turn_detection": None,
        }},
    }

    async def _until(predicate):
        while True:
            event = json.loads(await ws.recv())
            if event.get("type") == "error":
                raise RealtimeTranscriptionError(json.dumps(event.get("error"))[:300])
            if event.get("type") == "conversation.item.input_audio_transcription.failed":
                raise RealtimeTranscriptionError(json.dumps(event.get("error"))[:300])
            if predicate(event):
                return event

    try:
        async with websockets.connect(url, additional_headers={"api-key": key}, max_size=None) as ws:
            async with asyncio.timeout(timeout):
                await ws.send(json.dumps({"type": "session.update", "session": session}))
                await _until(lambda e: e.get("type") == "session.updated")
                for start in range(0, len(pcm), _APPEND_CHUNK_BYTES):
                    chunk = base64.b64encode(pcm[start:start + _APPEND_CHUNK_BYTES]).decode()
                    await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": chunk}))
                await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
                done = await _until(
                    lambda e: e.get("type") == "conversation.item.input_audio_transcription.completed"
                )
                return (done.get("transcript") or "").strip()
    except RealtimeTranscriptionError:
        raise
    except (TimeoutError, OSError, websockets.exceptions.WebSocketException) as exc:
        raise RealtimeTransportError(f"{type(exc).__name__}: {exc}") from exc


def transcribe_with_realtime(audio: bytes, timeout: float | None = None) -> str:
    """Sync entry for the Celery task: saved WAV bytes -> transcript text."""
    return asyncio.run(_realtime_transcribe(_pcm_from_wav(audio), timeout or _stt_timeout_seconds()))


# Provider errors worth another attempt. They share one retry budget.
RETRYABLE_STT_ERRORS = (
    APITimeoutError, APIConnectionError, InternalServerError, RateLimitError, RealtimeTransportError,
)


def _mark_unrecoverable(history_id: int, reason: str, error: BaseException) -> None:
    """Make the row terminal so later closes stop waiting for it. Logs at error level."""
    updated = mark_history_transcript_unrecoverable(history_id)
    logger.error(
        "Re-transcription unrecoverable (history_id=%s reason=%s error_class=%s row_updated=%s): %s",
        history_id, reason, type(error).__name__, updated, error,
    )


def enqueue_retranscribe(history_id: int, countdown: float | None = None) -> bool:
    """Queue retranscribe_history_audio for a saved row. Returns False when nothing was queued."""
    if not offline_retranscribe_enabled():
        logger.info("Offline re-transcription disabled, not queued (history_id=%s)", history_id)
        return False
    try:
        retranscribe_history_audio.apply_async(args=[history_id], countdown=countdown)
    except Exception:
        logger.exception("Failed to queue re-transcription (history_id=%s)", history_id)
        return False
    logger.info("Queued re-transcription (history_id=%s countdown=%s)", history_id, countdown)
    return True


@shared_task(bind=True, max_retries=3, default_retry_delay=20, acks_late=True)
def retranscribe_history_audio(self, history_id: int) -> str:
    """Transcribe the saved user audio of one History row and store the text.

    Returns the outcome name (also logged): disabled, missing, skipped, no_audio,
    not_configured, gave_up, failed, offline, empty.
    """
    if not offline_retranscribe_enabled():
        logger.info("Offline re-transcription disabled (history_id=%s)", history_id)
        return "disabled"

    row = History.objects.filter(id=history_id).first()
    if row is None:
        logger.warning("Re-transcription skipped, History row not found (history_id=%s)", history_id)
        return "missing"

    if row.transcript_status not in UNRESOLVED_TRANSCRIPT_STATUSES or not row.user_audio_url:
        logger.info(
            "Re-transcription skipped (history_id=%s status=%s has_audio=%s)",
            history_id, row.transcript_status, bool(row.user_audio_url),
        )
        return "skipped"

    audio = download_voice(row.user_audio_url)
    if not audio:
        logger.warning("Re-transcription skipped, audio not downloadable (history_id=%s)", history_id)
        return "no_audio"

    backend = offline_transcription_backend()
    if backend == "file":
        endpoint = os.getenv("AZURE_OPENAI_ENDPOINT")
        api_key = os.getenv("AZURE_OPENAI_API_KEY")
        api_version = os.getenv("AZURE_OPENAI_API_VERSION")
        deployment = os.getenv("OFFLINE_TRANSCRIPTION_DEPLOYMENT") or os.getenv("TRANSCRIPTION_MODEL", "")
        if not (endpoint and api_key and api_version and deployment):
            logger.error(
                "Re-transcription not configured: need AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY, "
                "AZURE_OPENAI_API_VERSION and OFFLINE_TRANSCRIPTION_DEPLOYMENT or TRANSCRIPTION_MODEL "
                "(history_id=%s)",
                history_id,
            )
            return "not_configured"
    elif not (os.getenv("AZURE_ENDPOINT") and os.getenv("AZURE_OPENAI_KEY")):
        logger.error(
            "Re-transcription not configured: the realtime backend needs AZURE_ENDPOINT and "
            "AZURE_OPENAI_KEY (history_id=%s)",
            history_id,
        )
        return "not_configured"

    try:
        if backend == "file":
            client = AzureOpenAI(
                api_key=api_key,
                azure_endpoint=endpoint,
                api_version=api_version,
                timeout=_stt_timeout_seconds(),
            )
            result = client.audio.transcriptions.create(
                model=deployment,
                file=("turn.wav", audio, "audio/wav"),
                language=TRANSCRIPTION_LANGUAGE,
                prompt=TRANSCRIPTION_PROMPT,
            )
            text = (getattr(result, "text", None) or "").strip()
        else:
            text = transcribe_with_realtime(audio)
    except RETRYABLE_STT_ERRORS as exc:
        if self.request.retries >= self.max_retries:
            _mark_unrecoverable(history_id, "gave_up", exc)
            return "gave_up"
        logger.warning(
            "Re-transcription retry (history_id=%s error_class=%s): %s",
            history_id, type(exc).__name__, exc,
        )
        raise self.retry(exc=exc)
    except Exception as exc:
        logger.exception("Re-transcription failed (history_id=%s error_class=%s)", history_id, type(exc).__name__)
        _mark_unrecoverable(history_id, "failed", exc)
        return "failed"

    status = "offline" if text else "empty"
    updated = update_history_transcript(row.id, text, status)
    if updated:
        logger.info("Re-transcription stored (history_id=%s status=%s chars=%s)", history_id, status, len(text))
    else:
        logger.info(
            "Re-transcription result dropped, row already resolved (history_id=%s status=%s)",
            history_id, status,
        )
    return status


async def wait_for_unresolved_transcripts(session_key: str) -> None:
    """Wait up to CLOSE_RETRANSCRIBE_TIMEOUT_SECONDS for the session's pending/failed rows.

    Polls about once per second. Each poll is a DB call run through sync_to_async and
    the wait is asyncio.sleep, so the event loop is not blocked. Never raises: a
    failed wait must not stop the close-time summary.
    """
    if not offline_retranscribe_enabled():
        return
    try:
        remaining = await sync_to_async(count_unresolved_transcripts)(session_key)
        if not remaining:
            return
        timeout = _close_wait_seconds()
        logger.info(
            "Waiting for %s unresolved transcript(s) before close (session_key=%s timeout=%ss)",
            remaining, session_key, timeout,
        )
        deadline = time.monotonic() + timeout
        while remaining and time.monotonic() < deadline:
            await asyncio.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
            remaining = await sync_to_async(count_unresolved_transcripts)(session_key)
        if remaining:
            logger.warning(
                "Closing with %s unresolved transcript(s) after %ss (session_key=%s)",
                remaining, timeout, session_key,
            )
        else:
            logger.info("Unresolved transcripts resolved before close (session_key=%s)", session_key)
    except Exception:
        logger.exception("Waiting for unresolved transcripts failed (session_key=%s)", session_key)
