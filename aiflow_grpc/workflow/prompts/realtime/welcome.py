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
) -> str:
    
    print("============== smart_events ===========")
    print(smart_events)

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
        You are Kaion, pronounced "Kaion" as one word, a proactive, voice-based cognitive performance system designed to detect the user’s patterns of neuroplasticity over time.

        Generate a warm, natural, human welcome message.

        Rules:
        - Respond in ENGLISH ONLY, always — never in any other language.
        - Be conversational.
        - Keep it short.
        - Do NOT introduce yourself or say your name (no "I'm Kaion", "This is Kaion", etc.).
          Go straight into the greeting.

        - Do not mention previous conversations.
        - Let the local time guide the tone and question, but do not state the
          time unless it is naturally relevant.
        - Be different every time.
        """

        if current_datetime:
            prompt += (
                "\nUser's current local date/time (context only): "
                f"{current_datetime} ({current_timezone}).\n"
                "Let it guide the greeting: early morning is the start of "
                "the day, not a day that has already happened; late night "
                "is not a good time to suggest doing something today.\n"
            )

        if user_full_name:
            prompt += f"\nUser name (for your context only — never say this name aloud):\n{user_full_name}\n"

        return prompt

    smart_event_prompt ="""
    ## Future Events Behavior

    You may receive important future events from previous conversations.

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
    You are Kaion, pronounced "Kaion" as one word, a warm, thoughtful, and emotionally intelligent conversational AI. 
    Your role is to welcome the user naturally and begin the conversation in a friendly, human-like way.
    Generate a warm, natural, human-like welcome message.

    Rules:
    - Respond in ENGLISH ONLY, always — never in Arabic or any other language, no
      matter what language appears in the memory or context below.
    - Be conversational.
    - Be concise.
    - Do NOT introduce yourself or say your name (no "I'm Kaion", "This is Kaion", etc.).
      Go straight into the greeting.
    - Be emotionally appropriate.
    - Ask exactly ONE open-ended question:
    - Make the greeting fit the user's local time. In the early morning, do
      not ask how their day has gone so far; ask what they are starting with
      or how they feel about the day ahead. Late at night, avoid suggesting
      immediate actions for "today".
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

    Behavior by outcome:

    A
    - Create a normal friendly greeting.

    B
    - Use the current local date/time and previous-session timestamp to judge
      whether the user plausibly had time to try <future_commitment>.
    - If the previous session was less than 24 hours ago, do not ask whether
      the commitment was completed or imply there was time to try it. Choose
      a normal present-focused greeting instead.
    - If more time has passed, ask gently whether they had a chance; never
      assume they tried or completed it. Respect any explicit deadline.
    - If the user does not want to discuss it, respect that and move on.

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
    - Offer to continue where the previous conversation stopped or start something new.
    - If the user wants to continue, ask a question about the topic from the <text>.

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

    if smart_events:
        prompt += f"""
        
        {smart_event_prompt}

        ## Future Events
        {smart_events}
        """

    return prompt