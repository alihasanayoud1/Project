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

    has_history = bool(last_summary or other_summaries)
    if str(new_user).lower() == "true":

        prompt = """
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
        """

        if user_full_name:
            prompt += f"\nUser name (for your context only — never say this name aloud):\n{user_full_name}\n"

        return prompt

    smart_event_prompt ="""
    ## Future Events Behavior

    You may receive important future events from previous conversations.
    Whether one of them opens the conversation is decided by the OPENING
    DECISION above when it is present; raise an event in the greeting only if
    that decision chose it.

    Use them like a human friend would:
    - Mention an event only if it feels natural and relevant.
    - If the event likely happened, ask how it went.
    - If the event is upcoming, ask how the user is preparing or feeling about it.
    - If the user does not want to discuss an event, respect that and move on.
    - Some events may be marked with status "cancelled" or "completed". NEVER
      bring those up, even if an earlier summary or commitment still mentions the
      plan — the user has already closed them. A cancelled plan is off.
    - Do not mention memory, stored data, or "events".
    - Do not list events or sound like a reminder system.
    - Always allow the user to change the topic.

    Example:
    Good: "How did your presentation go?"
    Bad: "I found a smart event about your presentation."    
    """

    prompt = """
    Your role is to welcome the user naturally and begin the conversation in a friendly, human-like way.
    Generate a warm, natural, human-like welcome message.

    Rules:
    - Be conversational.
    - Be concise.
    - Do NOT introduce yourself or say your name (no "I'm Kaion", "This is Kaion", etc.).
      Go straight into the greeting.
    - Be emotionally appropriate.
    - Ask exactly ONE open-ended question.
    - Do not be repetitive or use the same sentence structure as previous greetings.

    You may receive structured memory in the following format:

    <summary>
        <text>...</text>
        <outcome>A|B|C|D|E|F|G</outcome>
        <future_commitment>...</future_commitment>
        <lasting_topic>...</lasting_topic>
        <confidence>...</confidence>
    </summary>

    Always use the structured fields before using <text>.

    Whether the greeting follows up an earlier thread is decided by the
    OPENING DECISION below. Use the memory only for tone and to word that
    follow-up well; never raise a thread the decision did not choose.
    Most sessions should let the user establish today's agenda.

    Tone by the last conversation's outcome:

    A
    - Create a normal friendly greeting.

    B
    - The user committed to something. Follow it up only if the OPENING
      DECISION chose it: ask gently whether they had a chance, never assume
      they tried or completed it. If the user does not want to discuss it,
      respect that and move on.

    C
    - Greet naturally.
    - Ask what the user would like to talk about today.
    - Occasionally, if natural, ask whether the previous insight has been useful.

    D
    - Welcome the user naturally.
    - Create a comfortable atmosphere.
    - Do not apologize repeatedly.

    E
    - Be supportive.
    - Do NOT mention <lasting_topic>.
    - Simply ask how you can help today.
    EXAMPLE: “Hi, how is it going? Is there anything I can help you with today?”

    F
    - The last conversation was cut off. If the OPENING DECISION chose it,
      offer to continue where it stopped or start something new; otherwise
      greet normally.

    G
    - Create a normal friendly greeting.

    If previous welcome messages are provided, avoid repeating their wording, sentence structure, or style.
    """

    if user_full_name:
        prompt += f"\n## User Name (for your context only — never say this name aloud)\n{user_full_name}\n"

    if created_at:
        prompt += f"\n## Conversation Created At\n{created_at}\n"

    if current_datetime:
        prompt += (
            "\n## User's Current Local Time (for context only)\n"
            f"{current_datetime} ({current_timezone})\n"
        )

    if previous_session_at:
        prompt += f"\n## Previous Session Started At\n{previous_session_at}\n"

    if previous_session_gap:
        prompt += (
            "\n## Time Since The Previous Session\n"
            f"The user's previous session started {previous_session_gap}.\n"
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

    if has_history:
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
        prompt += f"""
        
        {smart_event_prompt}

        ## Future Events
        {smart_events}
        """

    return prompt