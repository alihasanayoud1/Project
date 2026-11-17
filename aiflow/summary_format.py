"""Compact the session-close summary so it stays useful inside 2000 characters."""

import re

from aiflow.text_limits import SESSION_SUMMARY_MAX_LENGTH, clip_stored_text

MAX_SUMMARY_SENTENCES = 3
MAX_SUMMARY_BODY = 1400


def _tag_value(raw, name):
    match = re.search(
        rf"<{name}>(.*?)</{name}>",
        raw,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        return ""
    return " ".join(match.group(1).split())


def _first_sentences(text, count=MAX_SUMMARY_SENTENCES):
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text.strip()) if part.strip()]
    if not parts:
        return text.strip()
    return " ".join(parts[:count])


def compact_session_summary(raw):
    """Keep welcome XML, but a short <text> (topic / feeling+cause / conclusion)."""
    if not isinstance(raw, str) or not raw.strip():
        return raw

    text = _tag_value(raw, "text") or " ".join(raw.split())
    text = clip_stored_text(_first_sentences(text), MAX_SUMMARY_BODY)
    outcome = _tag_value(raw, "outcome") or "A"
    commitment = _tag_value(raw, "future_commitment")
    lasting = _tag_value(raw, "lasting_topic")
    confidence = _tag_value(raw, "confidence") or "0.00"

    compact = (
        f"<text>{text}</text>\n"
        f"<outcome>{outcome}</outcome>\n"
        f"<future_commitment>{commitment}</future_commitment>\n"
        f"<lasting_topic>{lasting}</lasting_topic>\n"
        f"<confidence>{confidence}</confidence>"
    )
    return clip_stored_text(compact, SESSION_SUMMARY_MAX_LENGTH)
