"""Session-close safety net for smart events: plans the user stated in the
conversation that the live agent did not save."""

import json
import logging
import os
import re

from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.prompts.base.smart_event_extraction_prompt import BASE_PROMPT

logger = logging.getLogger(__name__)

MODEL = os.getenv("MODEL")
MAX_CONVERSATION_CHARS = 24000
MAX_EVENTS = 5
EVENT_TYPES = {"EVENT", "TASK", "REMINDER"}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def _clean_event(raw):
    """One validated event dict, or None when the model's item is unusable."""
    if not isinstance(raw, dict):
        return None
    value = raw.get("value")
    day = raw.get("date")
    if not isinstance(value, str) or not value.strip():
        return None
    if not isinstance(day, str) or not _DATE_RE.match(day.strip()):
        return None

    time_value = raw.get("time")
    match = _TIME_RE.match(time_value.strip()) if isinstance(time_value, str) else None
    clock = f"{int(match.group(1)):02d}:{match.group(2)}" if match else None

    event_type = str(raw.get("event_type") or "EVENT").strip().upper()
    recurrence_key = raw.get("recurrence_key")
    return {
        "value": " ".join(value.split()),
        "date": day.strip(),
        "time": clock,
        "event_type": event_type if event_type in EVENT_TYPES else "EVENT",
        "recurrence_key": recurrence_key.strip() if isinstance(recurrence_key, str) else "",
        "evidence": str(raw.get("evidence") or "")[:300],
    }


def parse_extraction(raw):
    """The model's JSON → list of clean events (at most MAX_EVENTS)."""
    items = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    cleaned = [event for event in (_clean_event(item) for item in items) if event]
    return cleaned[:MAX_EVENTS]


class SmartEventExtractor:
    def __init__(self, model=MODEL):
        from aiflow.workflow.agents.llm_clients import OPENAI_CLIENT
        self.client = OPENAI_CLIENT
        self.model = model

    def extract(self, conversation_text: str, saved_events: list, now_local: str, timezone_name: str):
        """Returns the list of new plans, or None when the model call fails."""
        if not conversation_text.strip():
            return []
        if len(conversation_text) > MAX_CONVERSATION_CHARS:
            # Keep the end: the latest version of a plan wins.
            conversation_text = conversation_text[-MAX_CONVERSATION_CHARS:]

        user_content = (
            f"NOW: {now_local} ({timezone_name})\n\n"
            f"ALREADY SAVED:\n{json.dumps(saved_events, ensure_ascii=False)}\n\n"
            f"CONVERSATION:\n{conversation_text}"
        )
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": BASE_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
            )
            save_response_token_usage(
                stage="smart_event_extraction",
                model_name=self.model or MODEL or "",
                response=response,
            )
            raw = json.loads(response.choices[0].message.content or "{}")
        except Exception:
            logger.exception("Smart event extraction failed")
            return None
        return parse_extraction(raw)
