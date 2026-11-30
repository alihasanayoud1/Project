"""Prompt blocks for the measured profile and for giving insights (Flow
strategy: "Definitions", Scenarios D and E, L3).

Shared by both prompt versions (v1 and v2), like enneagram_hypotheses.py:
it is user data and its handling, not a rule of either version.
"""

PROFILE_RULES = """Use these like PROVISIONAL items: to choose questions and to read what the user
shares. Never present them as facts about the user, and never name a test, trait, type,
facet or score. A line marked "below 60%" is too uncertain to build on: ask, don't assume."""


def _trend_text(trend):
    key = str(trend.get("key", "")).replace("_", " ").lower()
    before, after = trend.get("from") or {}, trend.get("to") or {}
    if before.get("side") != after.get("side"):
        return f"- {key} has moved from {before.get('side')} to {after.get('side')} in recent weeks"
    direction = "more" if (after.get("value") or 0) > (before.get("value") or 0) else "less"
    return f"- {key} has become {direction} {after.get('side')} in recent weeks"


def render_measured_profile(profile) -> str:
    """The MEASURED PROFILE block, or "" when there is nothing to use."""
    if not profile:
        return ""
    parts = []
    if profile.get("facets"):
        parts.append("Clear tendencies from the user's profiling:\n"
                     + "\n".join(f"- {f['text']}" for f in profile["facets"]))
    if profile.get("mbti"):
        parts.append("Also: " + "; ".join(profile["mbti"]) + ".")
    agent = profile.get("agent") or []
    if agent:
        lines = []
        for item in agent:
            line = f"- {item['text']}"
            if item.get("certainty") is not None and item["certainty"] < 0.6:
                line += " — below 60%: ask, don't assume"
            lines.append(line)
        parts.append("From conversations so far:\n" + "\n".join(lines))
    if profile.get("trends"):
        parts.append("Changing lately:\n" + "\n".join(_trend_text(t) for t in profile["trends"][:3]))
    if profile.get("gap_topics"):
        parts.append(
            "Still unknown about the user. When it fits, bring up one of these everyday topics; never ask "
            "about the gap itself or say why you ask:\n"
            + "\n".join(f"- {t['topic']}" for t in profile["gap_topics"])
        )
    if not parts:
        return ""
    return "MEASURED PROFILE (internal only — never mention)\n" + "\n".join(parts) + "\n" + PROFILE_RULES


INSIGHT_READY = """INSIGHTS — THE USER IS INSIGHT-READY
Material: only the profiling tendencies (PROFILE TENDENCIES or MEASURED PROFILE) and the two Enneagram
hypotheses (weighted), read together with what the user shared. Use the Enneagram strengths,
blind spots and defences that match the user's context.
When the user asks what you make of them, or accepts an initial read:
- give one to three insights, then ask how they land;
- new information only, preferably a blind spot; never restate what the user said explicitly,
  never repeat an argument already used in this conversation;
- read the tendencies and hypotheses together, in the context of what was shared, not one by one;
- hypotheses, not labels: "seems", "might", "could be", said to the user as "you" — never
  "they", "the user" or "this person";
- insight, not advice: no recommendations or improvement plans in this session.
Example. Tendencies: wary of risk, prefers proven ways; hypotheses: integrity first, then image.
User: "I'm afraid to speak in public."
WRONG (restates): "You seem scared of public speaking." WRONG (label): "You're a perfectionist."
RIGHT: "Your fear might be less about the audience and more about getting it wrong in front of
them, as if there's one correct way to do it and anything short of that doesn't count for you."
If they disagree, take it as information, ask what fits better, and do not argue."""

INSIGHT_OFFER = """If the user does not ask, then near the end of a conversation in which they shared
something meaningful, ask once, lightly, whether they would like to hear an initial read. If
they say no, close normally and do not ask again in this conversation."""

INSIGHT_NOT_READY = """INSIGHTS — NOT ENOUGH YET FOR CONCLUSIONS
If the user asks what you make of them, give no conclusions. Say briefly why (an outside view
needs something real to look at), without it sounding like a refusal, and invite a real example
from their life{topics}. Do not offer an initial read in this conversation."""


def render_insight_guidance(insight, offer_pending=False) -> str:
    """Scenario E (ready) or D (not ready); "" without profiling data. The
    early-picture offer is left to INITIAL_SYNTHESIS while it is pending."""
    if not insight:
        return ""
    if insight.get("ready"):
        return INSIGHT_READY if offer_pending else INSIGHT_READY + "\n" + INSIGHT_OFFER
    topics = [t["topic"] for t in insight.get("gap_topics") or []][:2]
    topic_text = ", for example " + " or ".join(topics) if topics else ""
    return INSIGHT_NOT_READY.format(topics=topic_text)
