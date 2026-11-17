"""Which realtime session prompt KAION uses.

PROMPT_VERSION=v1 is the frozen prompt in realtime_v1 (as of 11 November
2026). v2, the default, is the live prompt in realtime. The value is read
once when the service starts, so switching needs a restart, not a deploy.
"""

import importlib
import logging
import os

logger = logging.getLogger(__name__)

PROMPT_PACKAGES = {
    "v1": "aiflow.workflow.prompts.realtime_v1",
    "v2": "aiflow.workflow.prompts.realtime",
}
DEFAULT_PROMPT_VERSION = "v1"


def configured_prompt_version(raw=None) -> str:
    """The version from PROMPT_VERSION; an unknown value falls back to the default."""
    value = (os.getenv("PROMPT_VERSION", "") if raw is None else raw).strip().lower()
    if not value:
        return DEFAULT_PROMPT_VERSION
    if value not in PROMPT_PACKAGES:
        logger.warning(
            "PROMPT_VERSION=%r is not one of %s; using %s",
            value, sorted(PROMPT_PACKAGES), DEFAULT_PROMPT_VERSION,
        )
        return DEFAULT_PROMPT_VERSION
    return value


PROMPT_VERSION = configured_prompt_version()


def prompt_module(name: str, version: str | None = None):
    """The prompt module `name` (e.g. "converstion") of the given version,
    or of the configured one."""
    return importlib.import_module(f"{PROMPT_PACKAGES[version or PROMPT_VERSION]}.{name}")
