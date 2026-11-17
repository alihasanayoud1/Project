"""Caps for stored conversation text. No Django.

Write paths clip to these limits so a long LLM payload cannot fail the
surrounding save. Session close used to die on varchar(2000) and take
duration/status with it.

Each stored field owns its max; this module owns the clip algorithm.
"""

SESSION_SUMMARY_MAX_LENGTH = 2000


def clip_stored_text(text, max_length):
    """Return text if it fits, otherwise the first max_length characters.

    None and non-strings pass through unchanged so callers can treat
    "no value" separately from an empty string.
    """
    if not isinstance(text, str):
        return text
    if max_length < 0:
        raise ValueError("max_length must be >= 0")
    if len(text) <= max_length:
        return text
    return text[:max_length]
