import asyncio
import json
import logging
import os
import time
import sentry_sdk
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.layers import get_channel_layer
from asgiref.sync import sync_to_async
from aiflow.serializers import InitSessionSerializer
from aiflow.core.managers.session import SessionManager
from aiflow.consumers.utils.force_end_turn import force_end_turn, save_open_turn_on_disconnect
from aiflow.consumers.utils.handlers import (
        handle_audio,
        handle_message,
        handle_init,
        handle_kps_mode,
        handle_screen_mode,
        apply_mode_instructions,
        current_screen_mode,
        apply_kps_instructions,
    )
from aiflow.consumers.utils.game_events import (
        GAME_EVENTS,
        handle_game_event,
        on_user_turn,
        restore_game_context,
    )

from aiflow.consumers.utils.events import serialize_event
from aiflow.consumers.utils.agent_mode import (
    init_agent_mode,
    on_audio_forwarding_locked,
    on_playback_stopped_locked,
    send_initial_mode,
    stop_agent_mode,
)
from aiflow.consumers.utils.reliability import reliability_store
from aiflow.consumers.utils.rate_limit_retry import cancel_rate_limit_retry
from aiflow.consumers.utils.provider_faults import (
    is_provider_transport_reset,
    is_rate_limited,
    is_session_expiry,
    is_client_gone as _is_client_gone,
)
from aiflow.consumers.utils.ws_auth import authenticate_ws_token, extract_ws_token_from_scope
from aiflow.core.database import (
        update_session_tokens,
        update_user_session_audio_from_history,
        update_session_analysis_flag,
        create_log
    )
from aiflow.core.database.messages import save_error_message
from aiflow.core.database.sessions import suspend_session_db

USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"
TIME_TO_CHANGE_ACTIVITY = int(os.getenv("TIME_TO_CHANGE_ACTIVITY", 900))
GPT_MODEL = os.getenv("GPT_MODEL", "gpt-realtime-2")
PROVIDER_RECONSTRUCTION_MAX_ATTEMPTS = int(os.getenv("PROVIDER_RECONSTRUCTION_MAX_ATTEMPTS", "2"))
PROVIDER_RECONSTRUCTION_BACKOFF_SECONDS = float(os.getenv("PROVIDER_RECONSTRUCTION_BACKOFF_SECONDS", "1.0"))
logger = logging.getLogger(__name__)

_ASYNCIO_EXCEPTION_HANDLER_INSTALLED = False


def _log_task_exception(task: asyncio.Task, *, task_name: str, session_key=None):
    if task.cancelled():
        return
    exc = task.exception()
    if exc:
        logger.exception(
            "Background task '%s' failed (session_key=%s)",
            task_name, session_key,
            exc_info=exc,
        )


def _classify_close(close_code: int) -> str:
    """Return a human-readable category for a WebSocket close code."""
    if close_code in (1000, 1001):
        return "client_normal"
    if close_code == 1006:
        return "connection_dropped"
    if close_code in (1011, 1012, 1013):
        return "server_error"
    if close_code in (4401, 4403):
        return "auth_rejected"
    return "unknown"

class RealtimeWebSocketManager(AsyncWebsocketConsumer):
    async def connect(self):
        print("### CONNECT CALLED", flush=True)
        try:
            self.start_gettoknowyou=False
            self.finish_gettoknowyou=False
            self.current_agent = None
            self.message_is_harmful = False
            self.guardrail_id = None
            self.pending_end_session = False
            self.end_session_deferred = False
            self.session_ending = False
            self.end_session_task = None
            self.reply_audio_started_at = None
            self.reply_audio_bytes = 0
            self.response_in_progress = False
            self.rate_limit_retries = 0
            self.rate_limit_retry_pending = False
            self.rate_limit_retry_task = None
            self.response_idle_event = asyncio.Event()
            self.response_idle_event.set()
            self.message_send_lock = asyncio.Lock()
            self.current_response_id = None
            self.interrupted_response_id = None
            self.suppress_interrupted_audio = False
            self.current_turn_interrupted = False
            self.last_response_spoke = False
            self.session = None
            self.session_active = False
            self.outbound_event_lock = asyncio.Lock()
            self.session_ready = asyncio.Event()
            self.event_task = None
            self.counter_task = None
            self.session_key = None
            self.client_time_context = None
            self.pending_saves = set()
            self.last_save_task = None
            self.kps_mode = False
            self.game_mode = False
            self.current_game = None          # {"key", "name"} while a game is open
            self.game_question_open = False   # "how did the game go?" not answered yet
            self.pending_mode_reply = False
            self.pending_mode_reply_events = None
            self.awaiting_mode_reply = False
            self.user_id = None
            self.answer_id = None
            self.audio_chunks = []
            self.audio_chunks_input = []
            self.input_text = "start_converation"
            self.output_text = ""
            self.turn_steps = []              # ChatMessage steps of the running turn
            self.bot_step = None
            self.open_tool_calls = {}         # tool name -> call ids awaiting tool_end
            self.last_finalized_turn = None
            self.client_session_id = None
            self.agent = None
            self.recommendation = {}
            self.harmful_result = {}
            self.is_interrupted = False
            self.suppress_assistant_audio = False
            self.suppress_turn_events = False
            self.awaiting_agent_start_after_interrupt = False
            self.interrupt_finalizing_turn_id = None
            self.interrupt_waiting_audio_end = False
            self.interrupt_audio_end_received = False
            self.interrupt_transcription_received = False
            self.input_tokens = 0
            self.output_tokens = 0
            self.total_tokens = 0
            self.turn_id = 1
            self.chunk_received_count = 0
            self.chunk_forwarded_count = 0
            self.chunk_dropped_count = 0
            self.auth_user = None
            self.session_context = None
            self.session_started_at = None
            self.session_lifetime_task = None
            self.provider_session_id = None
            self._connect_time = time.monotonic()
            init_agent_mode(self)


            self.pending_emotion_signal = None
            self.channel_layer = None
            self.emotion_group_name = None

            token = extract_ws_token_from_scope(self.scope)
            self.token = token

            try:
                is_valid, user_payload, auth_source = await authenticate_ws_token(token)
            except Exception:
                logger.exception("authenticate_ws_token raised an unexpected exception")
                print(" close =========")
                await self.close(code=1011)
                return

            if not is_valid:
                close_code = 4401 if auth_source == "missing_token" else 4403
                logger.warning(
                    "WebSocket connection rejected: auth_source=%s close_code=%s",
                    auth_source, close_code,
                )
                print(" close =========")
                await self.close(code=close_code)
                return

            self.auth_user = user_payload or {}
            logger.info(
                "WebSocket connection accepted: user_id=%s",
                (self.auth_user or {}).get("user_id"),
            )
            await self.accept()

        except Exception:
            logger.exception("Unhandled exception in connect() — closing connection")
            try:
                print(" close =========")
                await self.close(code=1011)
            except Exception:
                logger.exception("Failed to close socket after connect() failure")

    def track_pending_save(self, coro):
        """Run a turn save in the background but keep a handle on it.

        disconnect() waits for these before counting turns, otherwise a user who
        leaves right after their last turn can be judged not ready for analysis.
        """
        task = asyncio.create_task(coro)
        self.pending_saves.add(task)
        task.add_done_callback(self.pending_saves.discard)
        task.add_done_callback(
            lambda t: _log_task_exception(t, task_name="save_message", session_key=self.session_key)
        )
        return task

    async def _await_pending_saves(self):
        if not self.pending_saves:
            return
        await asyncio.gather(*tuple(self.pending_saves), return_exceptions=True)

    async def disconnect(self, close_code):
        print(f"### DISCONNECT CALLED close_code={close_code} session_key={self.session_key}", flush=True)

        duration = round(time.monotonic() - self._connect_time, 1) if hasattr(self, "_connect_time") else None
        close_type = _classify_close(close_code)
        logger.info(
            "WebSocket disconnecting: session_key=%s user_id=%s close_code=%s "
            "close_type=%s session_active=%s duration_s=%s",
            self.session_key, self.user_id, close_code, close_type,
            self.session_active, duration,
        )

        self.session_active = False
        self.session_ready.clear()
        stop_agent_mode(self)
        cancel_rate_limit_retry(self, "disconnect")

        # Free the session for a reconnect before anything slow (closing the
        # provider connection can take seconds): until then a reconnect is
        # refused as session_still_active.
        suspend_expires_at = None
        suspend_done = False
        if self.session_key:
            try:
                await update_session_tokens(
                    self.session_key, self.input_tokens, self.output_tokens, self.total_tokens,
                )
                suspend_expires_at = await suspend_session_db(self.session_key)
                suspend_done = True
                if suspend_expires_at:
                    logger.info(
                        "Session suspended for reconnect until %s (session_key=%s)",
                        suspend_expires_at.isoformat(), self.session_key,
                    )
            except Exception:
                logger.exception("Could not suspend session at disconnect (session_key=%s)",
                                 self.session_key)

        if self.emotion_group_name and self.channel_layer:
            try:
                await self.channel_layer.group_discard(
                    self.emotion_group_name, self.channel_name
                )
            except Exception:
                logger.exception(
                    "Error leaving emotion signal group during disconnect (session_key=%s)",
                    self.session_key,
                )

        if self.event_task:
            self.event_task.cancel()
            try:
                await self.event_task
            except asyncio.CancelledError:
                pass

        # With provider events stopped, keep the user's last words (and any
        # partial reply) that would otherwise be lost with the connection.
        # The save is queued and awaited by _await_pending_saves below.
        if self.session_key:
            try:
                await save_open_turn_on_disconnect(self)
            except Exception:
                logger.exception(
                    "Could not save open turn on disconnect (session_key=%s)",
                    self.session_key,
                )

        if self.session:
            try:
                await self.session.close()
            except Exception:
                logger.exception(
                    "Error closing realtime session during disconnect (session_key=%s)",
                    self.session_key,
                )
            finally:
                self.session = None

        if self.session_context:
            try:
                await self.session_context.__aexit__(None, None, None)
            except Exception:
                logger.exception(
                    "Error exiting session context during disconnect (session_key=%s)",
                    self.session_key,
                )
            finally:
                self.session_context = None

        if self.session_key:
            await self._await_pending_saves()

            await update_user_session_audio_from_history(self.session_key)
            await update_session_analysis_flag(self.session_key)

            # Kept open for a reconnect; closed out when the window passes.
            await SessionManager.end_or_suspend_session(
                self.session_key, suspend_expires_at, suspended=suspend_done,
            )
            await reliability_store.incr_metric(self.session_key, "disconnects")

        if self.end_session_task:
            self.end_session_task.cancel()

        if self.session_lifetime_task:
            self.session_lifetime_task.cancel()
            try:
                await self.session_lifetime_task
            except asyncio.CancelledError:
                pass

        if self.counter_task:
            self.counter_task.cancel()
            try:
                await self.counter_task
            except asyncio.CancelledError:
                pass

    async def receive(self, text_data=None, bytes_data=None):
        try:
            if not text_data:
                return
            msg = json.loads(text_data)
            msg_type = msg.get("type")

            if msg_type == "interrupted":
                await force_end_turn(self, wait_for_audio_end=True)

            elif msg_type == "init":
                try:
                    await handle_init(self, msg, SessionManager, InitSessionSerializer, USE_AZURE, None)
                except Exception:
                    logger.exception(
                        "handle_init failed (session_key=%s user_id=%s)",
                        self.session_key, self.user_id,
                    )
                    await self.send_error_event(
                        message="Session initialization failed",
                        code="init_failed",
                        fatal=True,
                    )
                    return

                if self.session_key:
                    self.turn_id = await reliability_store.next_turn_id(self.session_key)
                    # handle_init returns normally after a failed init (it already
                    # sent a fatal error and closed the socket): only announce the
                    # mode for a session that is actually live.
                    if self.session_ready.is_set():
                        await send_initial_mode(self)

                    self.channel_layer = get_channel_layer()
                    self.emotion_group_name = f"{self.session_key}"

                    if self.channel_layer:
                        logger.info("Adding WebSocket to emotion signal group: %s", self.emotion_group_name)
                        await self.channel_layer.group_add(self.emotion_group_name, self.channel_name)

                    else:
                        logger.warning(
                            "No channel layer configured — emotion signals cannot "
                            "reach this live session (session_key=%s)",
                            self.session_key,
                        )
            else:
                try:
                    await asyncio.wait_for(self.session_ready.wait(), timeout=30.0)
                except asyncio.TimeoutError:
                    await self.send_error_event(message="Session initialization timed out", code="init_timeout", fatal=True)
                    return

                if msg_type == "audio":
                    await handle_audio(self, msg)
                    return

                if not self.session_active:
                    return
                if msg_type in ("kps_start", "kps_end"):
                    await handle_kps_mode(self, enable=msg_type == "kps_start")
                elif msg_type in GAME_EVENTS:
                    await handle_game_event(self, msg_type, msg)
                elif msg_type == "message":
                    on_user_turn(self)
                    await handle_message(self, msg)
                else:
                    await self.send_error_event(message=f"Unknown message type: {msg_type}", code="unknown_message_type")

        except Exception:
            logger.exception(
                "Unexpected error in receive (session_key=%s user_id=%s)",
                self.session_key, self.user_id,
            )
            await self.send_error_event(message="Receive failed", code="receive_error")

    async def _process_events(self):
        try:
            async for event in self.session:
                event_data = await serialize_event(self, event)
                if (
                    self.suppress_turn_events
                    and event.type != "audio_end"
                ):
                    continue
                try:
                    if event_data:
                        await self._send_client_event(event_data)
                except Exception as e:
                    if _is_client_gone(e):
                        logger.debug(
                            "WebSocket closed mid-stream, stopping event loop "
                            "(session_key=%s exc=%s)",
                            self.session_key, type(e).__name__,
                        )
                        self.session_active = False
                        return
                    logger.exception(
                        "Failed to send event to frontend (session_key=%s client=%s)",
                        self.session_key, self.scope.get("client"),
                    )

        except Exception as e:
            error_str = str(e)
            self.session_active = False

            if is_session_expiry(e):
                logger.warning(
                    "Event loop stopped: OpenAI session limit reached (session_key=%s)",
                    self.session_key,
                )
                await self.send_error_event(
                    message="Session expired: OpenAI 30-minute limit reached. Please start a new session.",
                    code="session_expired",
                    details=error_str,
                    fatal=True,
                )
                return

            if is_rate_limited(e):
                logger.warning(
                    "Provider rate-limited mid-session (session_key=%s exc=%s)",
                    self.session_key, type(e).__name__,
                )
                await self._handle_midsession_rate_limit(e)
                return

            if is_provider_transport_reset(e):
                logger.warning(
                    "Provider transport reset detected (session_key=%s exc=%s)",
                    self.session_key, type(e).__name__,
                )
                await self._handle_provider_transport_reset(e)
                return

            logger.exception(
                "Event loop stopped unexpectedly (session_key=%s client=%s)",
                self.session_key, self.scope.get("client"),
            )
            await self.send_error_event(
                message="Event loop stopped",
                code="event_loop_stopped",
                details=error_str,
                fatal=True,
            )

    async def _send_client_event(self, event_data):
        async with self.outbound_event_lock:
            if event_data.get("type") == "audio":
                if self.current_turn_interrupted:
                    return False
                if self.suppress_interrupted_audio:
                    return False
                # Switch to speaking (if needed) before the client gets the audio,
                # and track how long the client will take to play it.
                await on_audio_forwarding_locked(self, event_data.get("audio"))
            elif event_data.get("type") == "audio_interrupted":
                self.suppress_interrupted_audio = True
                self.interrupted_response_id = self.current_response_id
            elif (
                event_data.get("type") == "turn_ended"
                and event_data.get("turn_id") == self.turn_id
            ):
                last_turn = getattr(self, "last_finalized_turn", None)
                interrupted = bool(
                    event_data.get("interrupted")
                    or self.current_turn_interrupted
                    or (
                        last_turn
                        and last_turn.get("turn_id") == event_data.get("turn_id")
                        and last_turn.get("interrupted")
                    )
                )
                event_data["interrupted"] = interrupted
                if last_turn and last_turn.get("turn_id") == event_data.get("turn_id"):
                    last_turn["interrupted"] = interrupted
            await self.send(text_data=json.dumps(event_data))
            if event_data.get("type") == "audio_interrupted":
                # The client drops its playback queue at once: back to listening.
                await on_playback_stopped_locked(self)
            if event_data.get("type") == "turn_ended":
                last_turn = getattr(self, "last_finalized_turn", None)
                if last_turn and last_turn.get("turn_id") == event_data.get("turn_id"):
                    last_turn["turn_end_sent"] = True
            return True

    async def emotion_signal(self, event):
        self.pending_emotion_signal = {
            "prompt": event.get("prompt"),
            "emotion_class": event.get("emotion_class"),
            "history_id": event.get("history_id"),
        }

        outgoing_message = {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": self.pending_emotion_signal.get("prompt")}],
        }

        logger.info(
            "Injecting emotion signal into live model | "
            "session_key=%s user_id=%s turn_id=%s emotion_class=%s "
            "history_id=%s payload=%s",
            self.session_key,
            self.user_id,
            self.turn_id,
            self.pending_emotion_signal.get("emotion_class"),
            self.pending_emotion_signal.get("history_id"),
            json.dumps(outgoing_message, ensure_ascii=False),
        )

        try:
            await self.session_context.send_message(outgoing_message)
            logger.info(
                "Emotion signal delivered to model successfully | "
                "session_key=%s emotion_class=%s history_id=%s",
                self.session_key,
                self.pending_emotion_signal.get("emotion_class"),
                self.pending_emotion_signal.get("history_id"),
            )
            await sync_to_async(create_log)(
                session_key=self.client_session_id,
                input_data=outgoing_message,
                output_data={"status": "sent"},
                log_type="EmotionSignal",
                name="emotion_prompt_injected",
            )
        except Exception as e:
            logger.warning(
                "Failed to deliver emotion signal to model | "
                "session_key=%s emotion_class=%s history_id=%s error=%s",
                self.session_key,
                self.pending_emotion_signal.get("emotion_class"),
                self.pending_emotion_signal.get("history_id"),
                str(e),
            )
            await sync_to_async(create_log)(
                session_key=self.client_session_id,
                input_data=outgoing_message,
                output_data={"status": "failed", "error": str(e)},
                log_type="EmotionSignal",
                name="emotion_prompt_injected",
            )
        logger.info(
            "Emotion signal received and queued (session_key=%s emotion_class=%s)",
            self.session_key, self.pending_emotion_signal["emotion_class"],
        )

    async def _handle_midsession_rate_limit(self, exc: Exception):
        provider = "azure" if USE_AZURE else "openai"
        telemetry = {
            "provider": provider,
            "model": GPT_MODEL,
            "session_key": self.session_key,
            "user_id": self.user_id,
            "prior_provider_session_id": self.provider_session_id,
            "close_code": getattr(exc, "code", None),
            "close_reason": getattr(exc, "reason", None),
            "exc_type": type(exc).__name__,
            "exc_detail": str(exc),
            "stage": "rate_limited",
        }
        await reliability_store.incr_metric(self.session_key, "provider_reset_rate_limited")
        await self._log_recovery_outcome(telemetry, outcome="rate_limited")
        await self.send_reconnect_required(reason="upstream_rate_limit_429", details=str(exc))

    async def _handle_provider_transport_reset(self, exc: Exception):
        started = time.monotonic()
        provider = "azure" if USE_AZURE else "openai"
        telemetry = {
            "provider": provider,
            "model": GPT_MODEL,
            "session_key": self.session_key,
            "user_id": self.user_id,
            "prior_provider_session_id": self.provider_session_id,
            "close_code": getattr(exc, "code", None),
            "close_reason": getattr(exc, "reason", None),
            "exc_type": type(exc).__name__,
            "exc_detail": str(exc),
        }

        try:
            await force_end_turn(self)

        except Exception:
            logger.exception(
                "force_end_turn failed while preparing for provider reconstruction (session_key=%s)",
                self.session_key,
            )
            telemetry["stage"] = "declined_unsafe"
            telemetry["reason"] = "finalize_failed"
            await reliability_store.incr_metric(self.session_key, "provider_reset_declined_unsafe")
            await self._log_recovery_outcome(telemetry, outcome="declined_unsafe")
            await self.send_reconnect_required(reason="transport_reset_unsafe", details=str(exc))
            return

        await reliability_store.incr_metric(self.session_key, "provider_reset_attempts")
        await self.send_provider_rebuild_status("started")
        last_rebuild_exc = None
        for attempt in range(1, PROVIDER_RECONSTRUCTION_MAX_ATTEMPTS + 1):
            ok, rebuild_exc = await self._rebuild_provider_session()
            print(" ===== Rebild")
            if ok:
                telemetry["stage"] = "succeeded"
                telemetry["attempts"] = attempt
                telemetry["duration_ms"] = int((time.monotonic() - started) * 1000)
                await reliability_store.incr_metric(self.session_key, "provider_reset_succeeded")
                await self._log_recovery_outcome(telemetry, outcome="succeeded")
                await self.send_provider_rebuild_status("succeeded")

                return

            last_rebuild_exc = rebuild_exc
            if attempt < PROVIDER_RECONSTRUCTION_MAX_ATTEMPTS:
                await asyncio.sleep(PROVIDER_RECONSTRUCTION_BACKOFF_SECONDS * attempt)

        telemetry["stage"] = "gave_up"
        telemetry["attempts"] = PROVIDER_RECONSTRUCTION_MAX_ATTEMPTS
        telemetry["last_rebuild_exc"] = str(last_rebuild_exc) if last_rebuild_exc else None
        telemetry["duration_ms"] = int((time.monotonic() - started) * 1000)
        logger.error(
            "Provider reconstruction gave up after %s attempts (session_key=%s last_exc=%s)",
            PROVIDER_RECONSTRUCTION_MAX_ATTEMPTS, self.session_key, last_rebuild_exc,
        )
        await reliability_store.incr_metric(self.session_key, "provider_reset_gave_up")
        await self._log_recovery_outcome(telemetry, outcome="gave_up")
        await self.send_provider_rebuild_status("failed", details=str(last_rebuild_exc) if last_rebuild_exc else None)
        await self.send_reconnect_required(
            reason="transport_reset_rebuild_failed", details=str(exc)
        )

    async def send_provider_rebuild_status(self, status: str, details: str | None = None):
        payload = {
            "type": "provider_rebuild",
            "status": status,
            "turn_id": self.turn_id,
        }
        if details:
            payload["details"] = details

        try:
            await self.send(text_data=json.dumps(payload))
        except Exception as e:
            if not _is_client_gone(e):
                logger.exception(
                    "Failed to deliver provider_rebuild event to client (session_key=%s status=%s)",
                    self.session_key, status,
                )

    async def _rebuild_provider_session(self) -> tuple[bool, Exception | None]:
        old_session, old_context = self.session, self.session_context
        self.session, self.session_context = None, None
        await SessionManager._cleanup_realtime_session(old_session, old_context)

        new_session, new_context, error = await SessionManager.rebuild_session(
            self.session_key, self.user_id, self.token, use_azure=USE_AZURE,
        )
        if error is not None or new_session is None:
            return False, error

        self.session = new_session
        self.session_context = new_context
        self.session_active = True
        self.pending_mode_reply = False
        self.pending_mode_reply_events = None

        # The rebuilt provider session starts with the plain chat prompt and
        # without the conversation's notes: keep the KPS block, or tell KAION
        # again that the user is on the games page.
        screen = current_screen_mode(self)
        if screen:
            try:
                if screen == "game":
                    await restore_game_context(self)
                else:
                    await apply_mode_instructions(self.session, screen)
            except Exception:
                logger.exception(
                    "Failed restoring %s context after provider rebuild (session_key=%s)",
                    screen.upper(), self.session_key,
                )
                self.kps_mode = False
                self.game_mode = False
                self.current_game = None

        if reliability_store.enabled and self.session_key:
            for chunk_id, audio_bytes in await reliability_store.pop_pending_chunks(self.session_key, self.turn_id):
                try:
                    await self.session.send_audio(audio_bytes)
                    await reliability_store.mark_chunk_sent(self.session_key, self.turn_id, chunk_id)
                except Exception:
                    logger.warning(
                        "Failed to replay pending audio after reconstruction (session_key=%s)",
                        self.session_key,
                    )
                    break

        self.event_task = asyncio.create_task(self._process_events())
        self.event_task.add_done_callback(
            lambda t: _log_task_exception(t, task_name="_process_events", session_key=self.session_key)
        )
        return True, None

    async def _log_recovery_outcome(self, telemetry: dict, outcome: str):
        sentry_sdk.set_tag("provider_recovery_outcome", outcome)
        sentry_sdk.set_tag("provider_recovery_stage", telemetry.get("stage"))
        sentry_sdk.set_tag("provider", telemetry.get("provider"))
        sentry_sdk.set_tag("session_id", telemetry.get("session_key"))
        sentry_sdk.set_tag("user_id", telemetry.get("user_id"))
        sentry_sdk.set_context("provider_recovery", {
            **telemetry,
            "outcome": outcome,
            "correlation_id": telemetry.get("prior_provider_session_id"),
        })

        try:
            await sync_to_async(create_log)(
                session_key=self.session_key,
                input_data=telemetry,
                output_data={"outcome": outcome},
                log_type="Realtime",
                name="ProviderRecovery",
            )
        except Exception:
            logger.exception(
                "Failed to write provider recovery telemetry (session_key=%s outcome=%s)",
                self.session_key, outcome,
            )

    async def send_reconnect_required(self, reason: str, details: str | None = None, retryable: bool = True):
        payload = {
            "type": "reconnect_required",
            "code": reason,
            "retryable": retryable,
            "turn_id": self.turn_id,
            "message": "The connection to the voice service was briefly interrupted "
                       "and could not be automatically restored.",
        }
        if details:
            payload["details"] = details

        try:
            await sync_to_async(create_log)(
                session_key=self.session_key, input_data=payload,
                output_data=None, log_type="Realtime", name="Log",
            )
        except Exception:
            logger.exception(
                "Failed to write reconnect_required event to DB (session_key=%s)",
                self.session_key,
            )

        try:
            await self.send(text_data=json.dumps(payload))
        except Exception as e:
            if not _is_client_gone(e):
                logger.exception(
                    "Failed to deliver reconnect_required to client (session_key=%s)",
                    self.session_key,
                )

    async def send_error_event(self, message, code="internal_error", details=None, fatal=False):
        payload = {"type": "error", "code": code, "message": message, "fatal": fatal}
        if details:
            payload["details"] = details

        try:
            await sync_to_async(create_log)(
                session_key=self.session_key, input_data=payload,
                output_data=None, log_type="Realtime", name="Log",
            )
        except Exception:
            logger.exception(
                "Failed to write error event to DB (session_key=%s code=%s)",
                self.session_key, code,
            )

        if self.session_key:
            try:
                await save_error_message(
                    self.session_key, self.user_id, code, message, details=details, fatal=fatal,
                    turn_id=self.turn_id if getattr(self, "response_in_progress", False) else None,
                )
            except Exception:
                logger.exception(
                    "Failed to save error message (session_key=%s code=%s)",
                    self.session_key, code,
                )

        client_gone = False
        try:
            await self.send(text_data=json.dumps(payload))
        except Exception as e:
            client_gone = _is_client_gone(e)
            if client_gone:
                logger.debug(
                    "Could not deliver error event — client already disconnected "
                        "(session_key=%s client=%s code=%s exc=%s)",
                        self.session_key, self.scope.get("client"), code, type(e).__name__,
                )
            else:
                logger.exception(
                        "Unexpected failure delivering error event to client "
                        "(session_key=%s client=%s code=%s)",
                        self.session_key, self.scope.get("client"), code,
                )

        if fatal and not client_gone:
            try:
                print(" close =========")
                await self.close(code=1011)
            except Exception:
                logger.exception(
                    "Failed to close WebSocket after fatal error "
                    "(session_key=%s code=%s)",
                    self.session_key, code,
                )

    def _is_session_connected(self):
        try:
            return self.session and self.session_active and self.session._model and self.session._model._websocket is not None
        except Exception:
            logger.exception(
                "Failed to check session connection status (session_key=%s)",
                self.session_key,
            )
            return False