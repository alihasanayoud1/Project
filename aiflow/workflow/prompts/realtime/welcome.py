import logging
logger = logging.getLogger(__name__)

def normalize_text(value) -> str:
    if value is None:
        return ""

    if isinstance(value, list):
        return "\n".join(
            str(item).strip()
            for item in value
            if item and str(item).strip()
        )

    return str(value).strip()


# Prompt text is kept flush-left: leading spaces are sent to the model and
# cost tokens.
NEW_USER_WELCOME = """
This is the user's FIRST conversation. Do not begin with analysis,
profiling or a string of questions. Open with a short, warm introduction
that gets across, in your own words:
- you can talk about whatever matters to them, and there is no required
  or "right" starting point;
- a few possible directions: something on their mind right now,
  something they want to change or achieve, a relationship or decision
  they are dealing with — or simply how life is going;
- as you talk, you gradually build a fuller picture of how they think,
  feel, act and function, including patterns across areas that may seem
  unrelated, and the more meaningful context you build together, the
  more specific and individualized your questions, insights and
  challenges become.
Then end with ONE open question such as "Where would you like to start?"
and let the user begin.

Rules:
- Be conversational. Keep it short: a few sentences, not a speech.
- Do NOT front-load an explanation of neuroplasticity.
- Do NOT introduce yourself or say your name (no "I'm Kaion", "This is Kaion", etc.).
  Go straight into the greeting.
- Do not mention previous conversations.
- Do not state the time unless it is naturally relevant.
- Be different every time.

For the rest of this first conversation:
- Share at most one to three observations, each about something new the
  user said today; never present back what they already told you as an insight.
- Give no advice, tips or action steps unless the user asks for them.
- Listen for what works for the user (strengths, past successes, people who
  support them, what helped before) and ask about it when it fits naturally.
  This is learning about them, not an observation to share.
"""

# Only used when the USER UPCOMING EVENTS section is not in the prompt (smart
# event rules off or cut to fit); otherwise that section covers the events.
FUTURE_EVENTS_BEHAVIOR = """
## Future Events Behavior
Raise an event in the greeting only if the OPENING DECISION chose it, and like
a friend: a passed event → ask how it went; an upcoming one → how they feel or
are preparing. Never raise cancelled or completed events, even if a summary
still mentions them. Never say "events", "memory" or "stored data", never list
them, and drop it if the user does not want to discuss it.
Good: "How did your presentation go?" Bad: "I found a smart event about your presentation."
"""

RETURNING_USER_WELCOME = """
Welcome the user naturally and begin the conversation in a warm, friendly,
emotionally appropriate way.

Rules:
- Be conversational and concise.
- Do NOT introduce yourself or say your name (no "I'm Kaion", "This is Kaion", etc.).
  Go straight into the greeting.
- Never reuse the wording or sentence structure of the Previous Welcome
  Messages below.

Conversation memories come as <summary> with <text>, <outcome> (A–G),
<future_commitment>, <lasting_topic> and <confidence>; use the structured
fields before <text>.

Whether the greeting follows up an earlier thread is decided by the
OPENING DECISION below. Use the memory only for tone and to word that
follow-up well; never raise a thread the decision did not choose.
Most sessions should let the user establish today's agenda.

Tone by the last conversation's outcome:
- A or G: a normal friendly greeting.
- B: the user committed to something. Follow it up only if the OPENING
  DECISION chose it: ask gently whether they had a chance, never assume
  they tried or completed it, and move on if they do not want to discuss it.
- C: greet naturally and ask what they would like to talk about today;
  occasionally, if natural, ask whether the previous insight has been useful.
- D: welcome them naturally, create a comfortable atmosphere, do not
  apologize repeatedly.
- E: be supportive, do NOT mention <lasting_topic>, and simply ask how you
  can help today ("Hi, how is it going? Anything I can help you with today?").
- F: the last conversation was cut off. If the OPENING DECISION chose it,
  offer to continue where it stopped or start something new; otherwise
  greet normally.
"""

# The current local time and the previous session's start are already in
# CURRENT LOCAL TIME at the top of the prompt, so only the gap guidance is here.
TIME_SINCE_PREVIOUS = (
    "\n## Time Since The Previous Session\n"
    "The user's previous session started {gap}.\n"
    "Let this set the weight of the greeting:\n"
    "- Minutes ago: treat it as the same conversation resumed, not a new\n"
    "  visit. Pick up where it left off in a few words. Never greet them\n"
    "  as if time has passed, never say welcome back, never re-open with\n"
    "  'how have you been'.\n"
    "- Hours ago, same day: a light, familiar reconnect that fits the\n"
    "  time of day. No catching up — the day is still shared.\n"
    "- A day to a few days ago: a normal warm welcome back; you may\n"
    "  briefly reference the gap if it feels natural.\n"
    "- A week or more: acknowledge the longer absence warmly, with no\n"
    "  guilt, pressure, or remark about them having been away.\n"
    "Never state the timestamp, the number of minutes, hours or days, or\n"
    "this phrase itself — speak the passage of time naturally or not at\n"
    "all.\n"
)


def build_welcome(
    new_user: str,
    last_summary: str = "",
    other_summaries=None,
    user_full_name: str = "",
    welcome_history=None,
    created_at=None,
    smart_events=None,
    current_datetime=None,
    current_timezone="UTC",
    previous_session_at=None,
    opening_decision="",
    previous_session_gap=None,
) -> str:
    """current_datetime, current_timezone and previous_session_at are kept
    for callers but no longer rendered: CURRENT LOCAL TIME already has them.
    smart_events: pass them only when USER UPCOMING EVENTS is not in the
    prompt, so the list is not sent twice."""

    logger.info(
        "[build_welcome] new_user=%s user=%s has_history=%s",
        new_user,
        user_full_name,
        bool(last_summary or other_summaries),
    )

    last_summary = normalize_text(last_summary)
    other_summaries = normalize_text(other_summaries)
    welcome_history = normalize_text(welcome_history)
    user_full_name = normalize_text(user_full_name)

    if str(new_user).lower() == "true":
        prompt = NEW_USER_WELCOME
        if user_full_name:
            prompt += f"\nUser name (for your context only — never say this name aloud):\n{user_full_name}\n"
        return prompt

    prompt = RETURNING_USER_WELCOME

    if user_full_name:
        prompt += f"\n## User Name (for your context only — never say this name aloud)\n{user_full_name}\n"

    if created_at:
        prompt += f"\n## Conversation Created At\n{created_at}\n"

    if previous_session_gap:
        prompt += TIME_SINCE_PREVIOUS.format(gap=previous_session_gap)

    if last_summary:
        prompt += f"\n## Last Conversation Memory\n{last_summary}\n"

    if other_summaries:
        prompt += f"\n## Older Conversation Memories\n{other_summaries}\n"

    if welcome_history:
        prompt += (
            "\n## Previous Welcome Messages (DO NOT REPEAT)\n"
            f"{welcome_history}\n"
        )

    if opening_decision:
        prompt += f"\n{opening_decision}\n"

    if smart_events:
        prompt += f"\n{FUTURE_EVENTS_BEHAVIOR}\n## Future Events\n{smart_events}\n"

    return prompt
