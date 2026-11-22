"""Server-side recall, so an answer never depends on the model picking a tool.

The realtime model sometimes speaks a filler line ("let me think back") and
ends the turn without ever calling recall_related_events, which leaves the
user's question unanswered. When the user's words ask what followed, this
runs the same lookup and attaches the outcomes to the user's own turn, so the
model already holds them before it opens its mouth.

The always-on window is untouched. This is the same on-demand lookup, just
triggered by the user's words instead of the model's judgement.
"""

import re

from aiflow.core.managers.smart_event import EventService

# "What happened the last times I tried?" / "Have I talked about the gym
# before?" — questions that must be answered from stored outcomes, not from
# a promise to look.
_ASK_PAST = re.compile(
    r"\b("
    r"what happened"
    r"|what followed"
    r"|how did (it|that|they) go"
    r"|how'?d (it|that) go"
    r"|last time"
    r"|last times"
    r"|previous attempts?"
    r"|have (i|we) (talked|discussed|spoken)"
    r"|did (i|we) (talk|discuss|mention)"
    r"|(have|did) you remember"
    # Ordinary ways of asking the same thing. Without these the answer falls
    # back to the model choosing the tool, which is where it stalls.
    r"|(did|have) (i|we) ever"
    r"|what came of"
    r"|where did (it|that) (end up|go|land)"
    r"|how far did (i|we) get"
    r"|did (it|that) (stick|last|hold|work out)"
    r"|ever (stick|stuck|last|lasted|hold|held|happen|work out)"
    r")\b",
    re.IGNORECASE,
)

# The question itself rarely names the habit ("what happened the last times I
# tried?"), so recent user words supply it.
CONTEXT_CHARS = 600


def should_recall(text):
    return bool(isinstance(text, str) and _ASK_PAST.search(text))


def recall_query(text, context_text=None):
    """The user's question plus enough recent words to name the habit."""
    parts = []
    if isinstance(context_text, str) and context_text.strip():
        parts.append(context_text.strip()[-CONTEXT_CHARS:])
    if isinstance(text, str) and text.strip():
        parts.append(text.strip())
    return " ".join(parts).strip()


def recall_note(user_id, text, context_text=None):
    """One instruction line carrying the outcomes, or None when there is nothing.

    Returned as text to append to the user's turn. The model is told to answer
    from it and never to mention where it came from.
    """
    if not should_recall(text):
        return None

    query = recall_query(text, context_text)
    if not query:
        return None

    matches = EventService.recall_related(user_id, query)
    outcomes = [
        (row.get("outcome") or "").strip()
        for row in matches
        if (row.get("outcome") or "").strip()
    ]

    if not outcomes:
        return (
            "[context, never mention this line] Nothing stored on that yet. "
            "Your first sentence must say plainly, in one clause, that it has "
            "not come up between you before, then continue the conversation. "
            "No preamble, nothing about checking or thinking back, and do not "
            "offer to look: the lookup already ran."
        )

    joined = "; ".join(outcomes)
    return (
        "[context, never mention this line] What followed, newest first: "
        f"{joined}. Your first sentence must state every one of these "
        "outcomes. Do not say it has not come up, has not been discussed, "
        "or that you found nothing. No preamble, no dates, and do not call "
        "a lookup: it already ran."
    )
