"""Session-start tries when the provider refuses the instructions as too long.

The provider enforces a limit on session instructions (16,384 tokens at the
time of writing) and counts tokens its own way. So a session starts with the
richest prompt and falls back one step at a time, on the same connection:

    1. old prompt (v1), all data, nothing trimmed
    2. short prompt (v2), all data, nothing trimmed
    3. short prompt (v2), data trimmed to the budget

The provider's answer is read straight from the connection (a model listener)
before KAION speaks, so a refused try is never heard by the user.
PROMPT_FALLBACK_ENABLED=false turns this off: one try with the configured
prompt version and trimming, as before.
"""

import asyncio
import logging
import os
import re

logger = logging.getLogger(__name__)

ACCEPTED = "accepted"
REJECTED = "rejected"
NO_ANSWER = "no_answer"

PROMPT_ATTEMPTS = (
    {"version": "v1", "trim": False, "label": "old prompt, all data"},
    {"version": "v2", "trim": False, "label": "short prompt, all data"},
    {"version": "v2", "trim": True, "label": "short prompt, trimmed data"},
)
SINGLE_ATTEMPT = ({"version": None, "trim": True, "label": "configured prompt, trimmed data"},)

_PROVIDED_RE = re.compile(r"provided\s+(\d+)\s+tokens", re.IGNORECASE)


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        logger.warning("%s=%r is not a number; using %s", name, raw, default)
        return default


PROMPT_FALLBACK_ENABLED = _flag("PROMPT_FALLBACK_ENABLED", True)
# How long to wait for the provider to accept or refuse the instructions.
# No answer in time counts as accepted, so a slow provider never blocks a start.
PROMPT_VERDICT_TIMEOUT_SECONDS = _float_env("PROMPT_VERDICT_TIMEOUT_SECONDS", 5.0)


def prompt_attempts() -> tuple:
    return PROMPT_ATTEMPTS if PROMPT_FALLBACK_ENABLED else SINGLE_ATTEMPT


def _field(error, name):
    if isinstance(error, dict):
        return error.get(name)
    return getattr(error, name, None)


def is_instructions_too_long(error) -> bool:
    """The provider refused the session instructions for their length."""
    if error is None:
        return False
    message = str(_field(error, "message") or "")
    return (
        _field(error, "param") == "session.instructions"
        and "longer than" in message
    ) or message.startswith("Instructions cannot be longer than")


def provider_token_count(error) -> int | None:
    """The token count the provider says it saw, from its error message."""
    match = _PROVIDED_RE.search(str(_field(error, "message") or ""))
    return int(match.group(1)) if match else None


class InstructionsVerdict:
    """A model listener that waits for the provider's answer to the
    instructions we just sent: session.updated carrying them (accepted) or an
    "instructions too long" error (rejected). Other events are ignored."""

    def __init__(self):
        self._future = None
        self._expected = ""

    def arm(self, instructions: str) -> None:
        self._expected = instructions or ""
        self._future = asyncio.get_running_loop().create_future()

    def _matches(self, session: dict) -> bool:
        if "instructions" not in session:
            return True  # nothing echoed to compare: take the update as ours
        echoed = session.get("instructions") or ""
        return echoed == self._expected or (
            bool(self._expected) and echoed[:500] == self._expected[:500]
        )

    async def on_event(self, event) -> None:
        future = self._future
        if future is None or future.done() or getattr(event, "type", None) != "raw_server_event":
            return
        data = getattr(event, "data", None)
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind == "error" and is_instructions_too_long(data.get("error")):
            future.set_result((REJECTED, data.get("error") or {}))
        elif kind == "session.updated" and self._matches(data.get("session") or {}):
            future.set_result((ACCEPTED, None))

    async def wait(self, timeout: float = None) -> tuple:
        """(ACCEPTED | REJECTED | NO_ANSWER, error or None)."""
        try:
            return await asyncio.wait_for(
                asyncio.shield(self._future),
                timeout=PROMPT_VERDICT_TIMEOUT_SECONDS if timeout is None else timeout,
            )
        except asyncio.TimeoutError:
            return NO_ANSWER, None


class PromptRejectedError(Exception):
    """Every try was refused as too long."""
