"""Retry a model reply that the provider failed with a rate limit.

When Azure/OpenAI is over its rate limit, the realtime API does not raise: it
ends the reply with response.done status=failed and an error code such as
``inference_rate_limit_exceeded``. Nothing else follows, so without this the
agent silently goes back to listening and the user hears nothing (typically
right after a tool call such as fetch_game / submit_game).

The conversation items (the user's message, tool outputs) are already on the
provider session, so a plain ``response.create`` after a short back-off asks
for the same reply again. A retry is skipped when anything newer has happened
in the meantime: the user started talking, another reply was created, or the
session is closing. After the last try the client gets a non-fatal error event.
"""

import asyncio
import logging
import os

from agents.realtime.model_inputs import RealtimeModelSendRawMessage

from aiflow.consumers.utils.agent_mode import on_response_done
from aiflow.consumers.utils.reliability import reliability_store
from aiflow.core.database.messages import save_error_message
from aiflow.models import ChatErrorCode

logger = logging.getLogger(__name__)


def _int_env(name: str, default: int) -> int:
    try:
        return max(int(os.environ.get(name, default)), 0)
    except (TypeError, ValueError):
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return max(float(os.environ.get(name, default)), 0.0)
    except (TypeError, ValueError):
        return default


# Tries per user turn (0 turns retrying off).
RATE_LIMIT_RETRY_MAX = _int_env("RATE_LIMIT_RETRY_MAX", 3)
# Back-off before try n is BASE * 2**(n-1), capped at MAX_DELAY.
RATE_LIMIT_RETRY_BASE_SECONDS = _float_env("RATE_LIMIT_RETRY_BASE_SECONDS", 1.0)
RATE_LIMIT_RETRY_MAX_DELAY_SECONDS = _float_env("RATE_LIMIT_RETRY_MAX_DELAY_SECONDS", 6.0)

GAVE_UP_MESSAGE = "KAION is busy right now. Please say that again in a moment."

_RATE_LIMIT_CODES = {"inference_rate_limit_exceeded", "rate_limit_exceeded"}


def response_error(response) -> dict:
    response = response if isinstance(response, dict) else {}
    details = response.get("status_details")
    details = details if isinstance(details, dict) else {}
    error = details.get("error")
    return error if isinstance(error, dict) else {}


def is_rate_limited_response(response) -> bool:
    """True for a reply the provider failed because of a rate limit."""
    if not isinstance(response, dict) or response.get("status") != "failed":
        return False
    error = response_error(response)
    code = str(error.get("code") or "").lower()
    error_type = str(error.get("type") or "").lower()
    return code in _RATE_LIMIT_CODES or "rate_limit" in code or "rate_limit" in error_type


def retry_delay(attempt: int) -> float:
    """Seconds to wait before try ``attempt`` (1-based)."""
    delay = RATE_LIMIT_RETRY_BASE_SECONDS * (2 ** max(attempt - 1, 0))
    return min(delay, RATE_LIMIT_RETRY_MAX_DELAY_SECONDS)


def _cancel_task(session) -> None:
    task = getattr(session, "rate_limit_retry_task", None)
    session.rate_limit_retry_task = None
    if task and not task.done() and task is not asyncio.current_task():
        task.cancel()


def cancel_rate_limit_retry(session, reason: str, *, keep_budget: bool = False) -> None:
    """Drop a scheduled retry: something newer replaces it (user speech,
    disconnect).

    ``keep_budget=True`` (user speech) keeps the count of failed tries, so
    consecutive rate-limited replies still reach the give-up and the user
    hears GAVE_UP_MESSAGE instead of silence. The count resets when a reply
    completes or after the give-up."""
    pending = getattr(session, "rate_limit_retry_pending", False)
    attempts = getattr(session, "rate_limit_retries", 0)
    _cancel_task(session)
    session.rate_limit_retry_pending = False
    if not keep_budget:
        session.rate_limit_retries = 0
    if pending:
        logger.info(
            "Rate-limit retry cancelled (session_key=%s turn_id=%s reason=%s attempts_used=%s)",
            getattr(session, "session_key", None), getattr(session, "turn_id", None),
            reason, attempts,
        )


async def handle_response_done(session, response) -> None:
    """Call on every response.done, before the agent mode is updated.

    Schedules a retry for a rate-limited reply; notes a recovery when a reply
    completes after retries. Never raises."""
    try:
        response = response if isinstance(response, dict) else {}
        status = response.get("status")

        if status == "completed":
            attempts = getattr(session, "rate_limit_retries", 0)
            if attempts:
                logger.info(
                    "Rate-limited reply recovered (session_key=%s turn_id=%s response_id=%s attempts=%s)",
                    session.session_key, session.turn_id, response.get("id"), attempts,
                )
                await _incr_metric(session, "rate_limit_recovered")
            session.rate_limit_retries = 0
            session.rate_limit_retry_pending = False
            return

        if not is_rate_limited_response(response):
            return

        error = response_error(response)
        attempts = getattr(session, "rate_limit_retries", 0)
        await _incr_metric(session, "rate_limit_failed_replies")

        if getattr(session, "session_ending", False) or not getattr(session, "session_active", True):
            logger.info(
                "Rate-limited reply not retried: session closing (session_key=%s turn_id=%s response_id=%s)",
                session.session_key, session.turn_id, response.get("id"),
            )
            await _save_rate_limit_error(
                session, response, error, attempt=attempts, action="not_retried_session_closing",
            )
            return

        if attempts >= RATE_LIMIT_RETRY_MAX:
            await _give_up(session, response, error, attempts)
            return

        attempt = attempts + 1
        delay = retry_delay(attempt)
        session.rate_limit_retries = attempt
        # Keeps the agent in "thinking" while we wait (see agent_mode._agent_busy).
        session.rate_limit_retry_pending = True
        logger.warning(
            "Rate-limited reply, retrying (session_key=%s turn_id=%s response_id=%s "
            "attempt=%s/%s delay_s=%.1f error_code=%s error_message=%s)",
            session.session_key, session.turn_id, response.get("id"),
            attempt, RATE_LIMIT_RETRY_MAX, delay, error.get("code"), error.get("message"),
        )
        await _save_rate_limit_error(
            session, response, error, attempt=attempt, action="retrying", delay=delay,
        )
        _cancel_task(session)
        session.rate_limit_retry_task = asyncio.create_task(
            _retry_after(session, response.get("id"), attempt, delay)
        )
    except Exception:
        logger.exception(
            "Rate-limit retry handling failed (session_key=%s)",
            getattr(session, "session_key", None),
        )


async def _retry_after(session, failed_response_id, attempt: int, delay: float) -> None:
    try:
        await asyncio.sleep(delay)

        skip_reason = None
        if getattr(session, "session_ending", False) or not getattr(session, "session_active", True):
            skip_reason = "session_closing"
        elif getattr(session, "response_in_progress", False):
            skip_reason = "another_reply_in_progress"
        elif getattr(session, "current_response_id", None) != failed_response_id:
            skip_reason = "newer_reply_exists"

        if skip_reason:
            session.rate_limit_retry_pending = False
            logger.info(
                "Rate-limit retry skipped (session_key=%s turn_id=%s failed_response_id=%s attempt=%s reason=%s)",
                session.session_key, session.turn_id, failed_response_id, attempt, skip_reason,
            )
            return

        await session.session.model.send_event(
            RealtimeModelSendRawMessage(message={"type": "response.create"})
        )
        # response.created now keeps the agent busy; the flag is no longer needed.
        session.rate_limit_retry_pending = False
        logger.info(
            "Rate-limit retry sent (session_key=%s turn_id=%s failed_response_id=%s attempt=%s/%s)",
            session.session_key, session.turn_id, failed_response_id, attempt, RATE_LIMIT_RETRY_MAX,
        )
        await _incr_metric(session, "rate_limit_retries_sent")
    except asyncio.CancelledError:
        raise
    except Exception:
        session.rate_limit_retry_pending = False
        logger.warning(
            "Rate-limit retry could not be sent (session_key=%s turn_id=%s attempt=%s)",
            getattr(session, "session_key", None), getattr(session, "turn_id", None), attempt,
            exc_info=True,
        )
        await _back_to_listening(session)
    finally:
        if getattr(session, "rate_limit_retry_task", None) is asyncio.current_task():
            session.rate_limit_retry_task = None


async def _give_up(session, response, error, attempts) -> None:
    session.rate_limit_retries = 0
    session.rate_limit_retry_pending = False
    logger.error(
        "Rate-limit retries exhausted, reply dropped (session_key=%s turn_id=%s response_id=%s "
        "attempts=%s error_code=%s error_message=%s)",
        session.session_key, session.turn_id, response.get("id"),
        attempts, error.get("code"), error.get("message"),
    )
    await _incr_metric(session, "rate_limit_gave_up")
    # Saved here as a ChatMessage error row with the full context; the client
    # event below is sent directly so the row is not written twice.
    await _save_rate_limit_error(session, response, error, attempt=attempts, action="gave_up")
    try:
        await session._send_client_event({
            "type": "error",
            "code": ChatErrorCode.RATE_LIMIT.value,
            "message": GAVE_UP_MESSAGE,
            "fatal": False,
        })
    except Exception:
        logger.warning(
            "Failed sending rate-limit error to client (session_key=%s)",
            session.session_key, exc_info=True,
        )


async def _save_rate_limit_error(session, response, error, *, attempt, action, delay=None) -> None:
    """One ChatMessage ERROR row (error_code=rate_limit) per rate-limited reply."""
    session_key = getattr(session, "session_key", None)
    if not session_key:
        return
    details = {
        "action": action,
        "attempt": attempt,
        "max_attempts": RATE_LIMIT_RETRY_MAX,
        "response_id": response.get("id"),
        "provider_error_code": error.get("code"),
        "provider_error_message": error.get("message"),
    }
    if delay is not None:
        details["retry_delay_s"] = delay
    message = GAVE_UP_MESSAGE if action == "gave_up" else "Model reply failed: provider rate limit"
    try:
        # save_error_message is already async (@database_sync_to_async).
        await save_error_message(
            session_key,
            getattr(session, "user_id", None),
            ChatErrorCode.RATE_LIMIT.value,
            message,
            details=details,
            fatal=False,
            turn_id=getattr(session, "turn_id", None),
        )
    except Exception:
        logger.warning(
            "Failed saving rate-limit error message (session_key=%s action=%s)",
            session_key, action, exc_info=True,
        )


async def _back_to_listening(session) -> None:
    try:
        await on_response_done(session, None)
    except Exception:
        logger.debug("Agent mode reset after failed retry failed", exc_info=True)


async def _incr_metric(session, metric: str) -> None:
    if not getattr(session, "session_key", None):
        return
    try:
        await reliability_store.incr_metric(session.session_key, metric)
    except Exception:
        logger.debug("Metric %s not recorded", metric, exc_info=True)
