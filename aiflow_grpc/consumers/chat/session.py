"""Transport-agnostic text chat session (text in, streamed text out).

One instance per client connection. A transport subclass provides:

    async def send_event(self, payload: dict)   # deliver one event to the client
    async def close(self, code: int)             # end the connection
    self.scope                                   # dict; "client" is used in logs
    self.channel_name                            # channel-layer name for emotion signals

Client messages (dicts, same structure as the voice session's input):
init, message {content: [{type: "input_text", text}], client_message_id?},
interrupted, kps_start, kps_end.

Each user message is one turn: the agent runs with the conversation history
and its reply is streamed as text_delta events, then turn_ended. One turn runs
at a time; a new message or a cancel stops the current one, and what was
already written is kept (saved as interrupted).
"""
import asyncio
import logging
import time
import uuid

from asgiref.sync import sync_to_async
from channels.layers import get_channel_layer
from agents import Runner
from agents.exceptions import MaxTurnsExceeded

from aiflow.serializers import InitSessionSerializer
from aiflow.core.managers.session import SessionManager
from aiflow.consumers.utils.client_time import build_client_time_context, save_client_time_context
from aiflow.consumers.utils.provider_faults import is_client_gone, is_rate_limited
from aiflow.consumers.utils.reliability import reliability_store
from aiflow.consumers.utils.turn_state import (
    add_bot_text,
    add_tool_call,
    add_tool_output,
    apply_tool_output,
    begin_turn_steps,
    close_steps,
    finalize_turn,
    reset_turn,
    save_steps,
)
from aiflow.consumers.utils.ws_auth import authenticate_ws_token
from aiflow.core.database import (
    create_log,
    is_session_not_existing,
    update_session_tokens,
    update_user_session_audio_from_history,
    update_session_analysis_flag,
)
from aiflow.core.database.messages import save_error_message
from aiflow.core.database.tokens import save_response_token_usage_async

logger = logging.getLogger(__name__)

CHAT_INIT_TIMEOUT_SECONDS = 15
CHAT_IDLE_TIMEOUT_SECONDS = 1800
TEXT_TURN_TIMEOUT_SECONDS = 120
TEXT_MAX_TOOL_ROUNDS = 10
MAX_USER_MESSAGE_CHARS = 4000
CANCEL_WAIT_SECONDS = 10

# Hidden inputs: sent to the model as user messages but never shown or saved
# as the user's words (same as the voice session's "Hi Kaion" opener).
OPENER_INPUT = "Hi Kaion"
KPS_OPENER_INPUT = (
    "(The user just opened the KPS screen and has not written anything yet. "
    "Respond as KPS MODE describes for a reply without a new message from the user.)"
)


def _raw_field(raw, name):
    if isinstance(raw, dict):
        return raw.get(name)
    return getattr(raw, name, None)


class ChatSessionCore:
    async def send_event(self, payload: dict):
        raise NotImplementedError

    async def close(self, code: int = 1000):
        raise NotImplementedError

    # ------------------------------------------------------------ state

    def _init_state(self):
        self.session_key = None
        self.client_session_id = None
        self.user_id = None
        self.token = None
        self.auth_user = None
        self.client_time_context = None
        self.conversation = None
        self.session_active = False
        self.session_ending = False
        self.kps_mode = False

        # Per-turn state, read and reset by turn_state.py.
        self.input_text = "start_converation"
        self.output_text = ""
        self.turn_steps = []              # ChatMessage steps of the running turn
        self.bot_step = None
        self.audio_chunks = []
        self.audio_chunks_input = []
        self.current_agent = None
        self.message_is_harmful = False
        self.guardrail_id = None
        self.recommendation = {}
        self.harmful_result = {}
        self.answer_id = None
        self.start_gettoknowyou = False
        self.finish_gettoknowyou = False
        self.current_turn_interrupted = False
        self.turn_id = 1
        self.last_finalized_turn = None
        self.pending_saves = set()
        self.last_save_task = None
        self.input_tokens = 0
        self.output_tokens = 0
        self.total_tokens = 0

        # Turn runner.
        self.turn_task = None
        self.current_result = None
        self._cancel_requested = False
        self._end_session_called = False
        self._tool_names = {}
        self._response_id = None
        self._seq = 0
        self.pending_hidden_inputs = []   # emotion prompts waiting for the next turn

        self.channel_layer = None
        self.emotion_group_name = None
        self.idle_task = None
        self._connect_time = time.monotonic()
        self._last_activity = time.monotonic()

    @property
    def turn_running(self) -> bool:
        return self.turn_task is not None and not self.turn_task.done()

    async def authenticate(self, token) -> int | None:
        """Validate the client token. Returns None when accepted, otherwise
        the close code to reject the connection with."""
        self.token = token
        try:
            is_valid, user_payload, auth_source = await authenticate_ws_token(token)
        except Exception:
            logger.exception("authenticate_ws_token raised an unexpected exception")
            return 1011

        if not is_valid:
            close_code = 4401 if auth_source == "missing_token" else 4403
            logger.warning(
                "Chat connection rejected: auth_source=%s close_code=%s",
                auth_source, close_code,
            )
            return close_code

        self.auth_user = user_payload or {}
        logger.info("Chat connection accepted: user_id=%s", self.auth_user.get("user_id"))
        return None

    def track_pending_save(self, coro):
        """Run a turn save in the background but keep a handle on it, so
        shutdown() can wait for it before counting turns."""
        task = asyncio.create_task(coro)
        self.pending_saves.add(task)
        task.add_done_callback(self.pending_saves.discard)
        task.add_done_callback(self._log_save_failure)
        return task

    def _log_save_failure(self, task):
        if not task.cancelled() and task.exception():
            logger.error(
                "Turn save failed (session_key=%s)", self.session_key,
                exc_info=task.exception(),
            )

    async def _await_pending_saves(self):
        if self.pending_saves:
            await asyncio.gather(*tuple(self.pending_saves), return_exceptions=True)

    async def _send_client_event(self, payload):
        try:
            await self.send_event(payload)
        except Exception as e:
            if is_client_gone(e):
                return False
            raise
        if payload.get("type") == "turn_ended":
            last_turn = self.last_finalized_turn
            if last_turn and last_turn.get("turn_id") == payload.get("turn_id"):
                last_turn["turn_end_sent"] = True
        return True

    # ------------------------------------------------------------ client messages

    async def handle_client_message(self, msg: dict):
        """Dispatch one decoded client message ({"type": ..., ...})."""
        try:
            self._last_activity = time.monotonic()
            msg_type = msg.get("type")

            if msg_type == "init":
                try:
                    await self._handle_init(msg)
                except Exception:
                    logger.exception(
                        "Chat init failed (session_key=%s user_id=%s)", self.session_key, self.user_id,
                    )
                    await self.send_error_event(
                        message="Session initialization failed", code="init_failed", fatal=True,
                    )
                return

            if not self.session_active:
                await self.send_error_event(message="Send init first", code="init_required")
                return

            if msg_type == "message":
                await self._handle_user_message(msg)
            elif msg_type == "interrupted":
                await self.cancel_turn()
            elif msg_type in ("kps_start", "kps_end"):
                await self._handle_kps_mode(enable=msg_type == "kps_start")
            else:
                await self.send_error_event(message=f"Unknown message type: {msg_type}", code="unknown_message_type")

        except Exception:
            logger.exception(
                "Unexpected error handling client message (session_key=%s user_id=%s)",
                self.session_key, self.user_id,
            )
            await self.send_error_event(message="Receive failed", code="receive_error")

    async def _handle_init(self, msg):
        if self.session_key:
            await self.send_error_event(message="Session already initialized", code="already_initialized")
            return

        serializer = InitSessionSerializer(data=msg)
        if not serializer.is_valid():
            await self.send_error_event(
                message="Invalid init payload",
                code="invalid_init_payload",
                details=serializer.errors,
                fatal=True,
            )
            return

        data = serializer.validated_data
        self.session_key = data["session_id"]
        self.client_session_id = data["session_id"]
        self.user_id = data["user_id"]
        self.client_time_context = build_client_time_context(data)

        if not await is_session_not_existing(self.session_key, self.user_id):
            await self.send_error_event(
                message="Session already exists",
                code="session_already_exists",
                fatal=True,
            )
            return

        try:
            conversation, new_session, error = await asyncio.wait_for(
                SessionManager.create_text_session(
                    self.session_key,
                    self.user_id,
                    self.token,
                    client_time_context=self.client_time_context,
                    has_reply=lambda: bool(self.output_text.strip()),
                ),
                timeout=CHAT_INIT_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            await self.send_error_event(message="Session setup timed out", code="session_timeout", fatal=True)
            return

        if error or conversation is None:
            error = error or {}
            await self.send_error_event(
                message=error.get("message", "Failed to create session"),
                code=error.get("code", "session_create_failed"),
                details=error or None,
                fatal=True,
            )
            return

        if self.client_time_context:
            await save_client_time_context(self.session_key, self.client_time_context)

        self.conversation = conversation
        self.session_active = True
        if reliability_store.enabled:
            self.turn_id = await reliability_store.next_turn_id(self.session_key)
        await self._join_emotion_group()

        await self._send_client_event({"type": "init_success"})
        if CHAT_IDLE_TIMEOUT_SECONDS > 0:
            self.idle_task = asyncio.create_task(self._idle_watchdog())

        if new_session:
            # KAION writes first in a new session, as it speaks first in voice.
            self._start_turn([{"role": "user", "content": OPENER_INPUT}])

    async def _handle_user_message(self, msg):
        parts = [p for p in (msg.get("content") or []) if isinstance(p, dict)]
        unsupported = sorted({str(p.get("type")) for p in parts if p.get("type") != "input_text"})
        if unsupported:
            await self.send_error_event(
                message="Only text is supported: send content parts of type input_text",
                code="unsupported_content",
                details={"unsupported_types": unsupported},
            )
            return
        text = "\n".join((p.get("text") or "").strip() for p in parts).strip()
        if not text:
            await self.send_error_event(message="Message is empty", code="empty_message")
            return
        if len(text) > MAX_USER_MESSAGE_CHARS:
            await self.send_error_event(
                message=f"Message is longer than {MAX_USER_MESSAGE_CHARS} characters",
                code="message_too_long",
            )
            return
        if self.session_ending:
            await self.send_error_event(message="The session has ended", code="session_ending")
            return

        await self.cancel_turn()

        # Emotion signals that arrived during the previous reply go in just
        # before the user's words, so the model sees them with this message.
        items = self.pending_hidden_inputs + [{"role": "user", "content": text}]
        self.pending_hidden_inputs = []
        self.input_text = text
        self._start_turn(items, client_message_id=msg.get("client_message_id"))

    async def _handle_kps_mode(self, enable: bool):
        """The app moved onto ("kps_start") or off ("kps_end") the KPS screen.
        Same conversation; only the KPS block is added to / removed from the
        system prompt. KAION writes first when the KPS screen opens."""
        ack = {"type": "kps_started" if enable else "kps_ended"}
        if self.kps_mode == enable:
            await self._send_client_event(ack)
            return

        await self.cancel_turn()
        self.conversation.set_kps_mode(enable)
        self.kps_mode = enable
        logger.info("KPS mode %s (session_key=%s)", "started" if enable else "ended", self.session_key)
        await self._send_client_event(ack)

        if enable and not self.session_ending:
            self._start_turn([{"role": "user", "content": KPS_OPENER_INPUT}])

    async def cancel_turn(self) -> bool:
        """Stop the reply being written. Returns True if one was running."""
        task = self.turn_task
        if task is None or task.done():
            return False
        self._cancel_requested = True
        if self.current_result is not None:
            self.current_result.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=CANCEL_WAIT_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("Turn did not stop after cancel; cancelling task (session_key=%s)", self.session_key)
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        except Exception:
            pass
        return True

    # ------------------------------------------------------------ turns

    def _start_turn(self, new_items, client_message_id=None):
        self._cancel_requested = False
        self._end_session_called = False
        self._tool_names = {}
        self._response_id = f"resp_{uuid.uuid4().hex[:16]}"
        self._seq = 0
        begin_turn_steps(self)
        self.turn_task = asyncio.create_task(self._run_turn(new_items, client_message_id))
        self.turn_task.add_done_callback(self._log_turn_failure)

    def _log_turn_failure(self, task):
        if not task.cancelled() and task.exception():
            logger.error(
                "Chat turn task failed (session_key=%s)", self.session_key,
                exc_info=task.exception(),
            )

    async def _run_turn(self, new_items, client_message_id):
        conversation = self.conversation
        history_before = list(conversation.history)

        started = {"type": "response_started", "turn_id": self.turn_id, "response_id": self._response_id}
        if client_message_id:
            started["client_message_id"] = client_message_id
        await self._send_client_event(started)

        result = None
        error = None
        try:
            result = Runner.run_streamed(
                conversation.agent,
                input=history_before + list(new_items),
                context=conversation.context,
                max_turns=TEXT_MAX_TOOL_ROUNDS,
            )
            self.current_result = result
            if self._cancel_requested:  # cancelled before the run existed
                result.cancel()
            async with asyncio.timeout(TEXT_TURN_TIMEOUT_SECONDS):
                async for event in result.stream_events():
                    await self._forward_stream_event(event)
        except asyncio.CancelledError:
            if result is not None:
                result.cancel()
            raise
        except Exception as e:
            error = e
            if result is not None:
                result.cancel()
        finally:
            self.current_result = None

        await self._record_usage(result)

        interrupted = self._cancel_requested or error is not None
        if not interrupted:
            await self._send_client_event({
                "type": "text_done",
                "response_id": self._response_id,
                "text": self.output_text,
            })
            conversation.set_history(result.to_input_list())
        elif self.output_text or self._cancel_requested:
            # Keep what the user said and what was already written; the
            # cancelled turn's tool calls are dropped (they may be incomplete).
            partial = [{"role": "assistant", "content": self.output_text}] if self.output_text else []
            conversation.set_history(history_before + list(new_items) + partial)
        # else: the model failed before writing anything. The history is left
        # as it was so the client can simply send the message again.

        if error is not None and not self._cancel_requested:
            await self._report_turn_error(error)

        end_session = self._end_session_called and not interrupted
        await self._finish_turn(interrupted)
        self._last_activity = time.monotonic()

        if end_session:
            await self._send_end_session()
        elif (
            self.pending_hidden_inputs
            and not interrupted
            and self.session_active
            and not self.session_ending
        ):
            items, self.pending_hidden_inputs = self.pending_hidden_inputs, []
            self._start_turn(items)

    async def _forward_stream_event(self, event):
        if event.type == "raw_response_event":
            data = event.data
            data_type = getattr(data, "type", None)
            if data_type == "response.output_text.delta" and getattr(data, "delta", None):
                await self._send_delta(data.delta)
            elif (
                data_type == "response.output_item.added"
                and getattr(getattr(data, "item", None), "type", None) == "message"
                and self.output_text
                and not self.output_text[-1].isspace()
            ):
                # A new message after a tool call: keep it apart from the first.
                await self._send_delta("\n\n")

        elif event.type == "agent_updated_stream_event":
            self.current_agent = event.new_agent.name
            await self._send_client_event({"type": "agent_start", "agent": event.new_agent.name})

        elif event.type == "run_item_stream_event":
            item = event.item
            if event.name == "tool_called":
                name = _raw_field(item.raw_item, "name") or ""
                call_id = _raw_field(item.raw_item, "call_id")
                self._tool_names[call_id] = name
                add_tool_call(self, call_id, name, _raw_field(item.raw_item, "arguments"))
                await self._send_client_event({"type": "tool_start", "tool": name, "call_id": call_id})

            elif event.name == "tool_output":
                call_id = _raw_field(item.raw_item, "call_id")
                name = self._tool_names.pop(call_id, "")
                output = item.output
                add_tool_output(self, call_id, name, output)
                if name == "end_session":
                    logger.info("End session tool called (session_key=%s)", self.session_key)
                    self._end_session_called = True
                replacement = await apply_tool_output(self, name, output)
                await self._send_client_event(
                    replacement or {"type": "tool_end", "tool": name, "output": str(output), "call_id": call_id}
                )

            elif event.name == "handoff_occured":
                await self._send_client_event({
                    "type": "handoff",
                    "from": item.source_agent.name,
                    "to": item.target_agent.name,
                })

    async def _send_delta(self, delta: str):
        self.output_text += delta
        add_bot_text(self, delta)
        self._seq += 1
        await self._send_client_event({
            "type": "text_delta",
            "response_id": self._response_id,
            "seq": self._seq,
            "delta": delta,
        })

    async def _finish_turn(self, interrupted: bool):
        has_content = bool(self.output_text) or self.input_text not in ("", "start_converation")
        if has_content:
            await finalize_turn(self, interrupted=interrupted)
            return
        # Nothing was said or written (e.g. a hidden turn cancelled at once):
        # close the response for the client. Only tool steps, if any ran,
        # are kept.
        await save_steps(
            self.client_session_id, self.user_id, self.turn_id, close_steps(self.turn_steps, interrupted),
        )
        await self._send_client_event({
            "type": "turn_ended",
            "turn_id": self.turn_id,
            "interrupted": interrupted,
            "input_text": "",
            "output_text": "",
        })
        await reset_turn(self)

    async def _record_usage(self, result):
        try:
            usage = result.context_wrapper.usage if result is not None else None
        except Exception:
            usage = None
        if not usage:
            return
        self.input_tokens += usage.input_tokens or 0
        self.output_tokens += usage.output_tokens or 0
        self.total_tokens += usage.total_tokens or 0
        try:
            await save_response_token_usage_async(
                stage="text chat",
                model_name=self.conversation.model_name,
                response={"usage": {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens}},
            )
        except Exception as e:
            logger.warning("Failed to save token usage: %s", e)

    async def _report_turn_error(self, error):
        if isinstance(error, TimeoutError):
            code = "turn_timeout"
        elif is_rate_limited(error):
            code = "upstream_rate_limit_429"
        elif isinstance(error, MaxTurnsExceeded):
            code = "max_tool_rounds"
        else:
            code = "model_error"
        logger.warning(
            "Chat turn failed (session_key=%s turn_id=%s code=%s): %s",
            self.session_key, self.turn_id, code, error,
            exc_info=error if code == "model_error" else None,
        )
        await self.send_error_event(
            message="The assistant could not finish this reply. Please send your message again.",
            code=code,
            details=str(error),
        )

    async def _send_end_session(self):
        """KAION closed the conversation (end_session tool). The client should
        close the connection; further messages are refused."""
        self.session_ending = True
        logger.info("Sending end_session to client (session_key=%s)", self.session_key)
        await self._send_client_event({"type": "end_session", "session_id": self.client_session_id})

    # ------------------------------------------------------------ emotion signals

    async def _join_emotion_group(self):
        """Subscribe to emotion signals published for this session
        (views.py group_sends "emotion.signal" to the session_key group)."""
        self.channel_layer = get_channel_layer()
        self.emotion_group_name = f"{self.session_key}"
        if self.channel_layer:
            await self.channel_layer.group_add(self.emotion_group_name, self.channel_name)
        else:
            logger.warning(
                "No channel layer configured — emotion signals cannot reach this "
                "session (session_key=%s)", self.session_key,
            )

    async def emotion_signal(self, event):
        """An emotion pattern was detected for this user. When idle, KAION
        responds to it right away (as in voice); during a reply it is held
        and given to the model with the next turn."""
        prompt = event.get("prompt")
        if not prompt or not self.session_active or self.session_ending:
            return

        item = {"role": "user", "content": prompt}
        if self.turn_running:
            self.pending_hidden_inputs.append(item)
            status = "queued"
        else:
            self._start_turn([item])
            status = "sent"

        logger.info(
            "Emotion signal %s (session_key=%s emotion_class=%s history_id=%s)",
            status, self.session_key, event.get("emotion_class"), event.get("history_id"),
        )
        try:
            await sync_to_async(create_log)(
                session_key=self.client_session_id,
                input_data={"type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]},
                output_data={"status": status},
                log_type="EmotionSignal",
                name="emotion_prompt_injected",
            )
        except Exception:
            logger.exception("Failed to log emotion signal (session_key=%s)", self.session_key)

    # ------------------------------------------------------------ lifecycle

    async def _idle_watchdog(self):
        interval = min(60.0, CHAT_IDLE_TIMEOUT_SECONDS)
        while self.session_active:
            await asyncio.sleep(interval)
            if self.turn_running:
                continue
            if time.monotonic() - self._last_activity >= CHAT_IDLE_TIMEOUT_SECONDS:
                logger.info("Closing idle chat session (session_key=%s)", self.session_key)
                await self.send_error_event(
                    message="Session closed after inactivity",
                    code="idle_timeout",
                    fatal=True,
                )
                return

    async def shutdown(self, close_code):
        duration = round(time.monotonic() - self._connect_time, 1)
        logger.info(
            "Chat connection closing: session_key=%s user_id=%s close_code=%s "
            "session_active=%s duration_s=%s",
            self.session_key, self.user_id, close_code, self.session_active, duration,
        )
        self.session_active = False
        self.pending_hidden_inputs = []

        # Keep a half-written reply: it is saved as an interrupted turn.
        await self.cancel_turn()

        if self.idle_task:
            self.idle_task.cancel()
            try:
                await self.idle_task
            except asyncio.CancelledError:
                pass

        if self.emotion_group_name and self.channel_layer:
            try:
                await self.channel_layer.group_discard(self.emotion_group_name, self.channel_name)
            except Exception:
                logger.exception(
                    "Error leaving emotion signal group (session_key=%s)", self.session_key,
                )

        if self.session_key and self.conversation is not None:
            await self._await_pending_saves()

            await update_session_tokens(self.session_key, self.input_tokens, self.output_tokens, self.total_tokens)
            await update_user_session_audio_from_history(self.session_key)
            await update_session_analysis_flag(self.session_key)

            await SessionManager.close_session(self.session_key)
            await reliability_store.incr_metric(self.session_key, "disconnects")

    async def send_error_event(self, message, code="internal_error", details=None, fatal=False):
        payload = {"type": "error", "code": code, "message": message, "fatal": fatal}
        if details:
            payload["details"] = details

        try:
            await sync_to_async(create_log)(
                session_key=self.session_key, input_data=payload,
                output_data=None, log_type="Chat", name="Log",
            )
        except Exception:
            logger.exception("Failed to write error event to DB (session_key=%s code=%s)", self.session_key, code)

        if self.session_key:
            try:
                await save_error_message(
                    self.session_key, self.user_id, code, message, details=details, fatal=fatal,
                    turn_id=self.turn_id if self.turn_running else None,
                )
            except Exception:
                logger.exception("Failed to save error message (session_key=%s code=%s)", self.session_key, code)

        try:
            delivered = await self._send_client_event(payload)
        except Exception:
            logger.exception("Failed to deliver error event (session_key=%s code=%s)", self.session_key, code)
            delivered = False
        if fatal and delivered:
            await self.close(code=1011)
