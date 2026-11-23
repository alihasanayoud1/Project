# Text-chat variant of the GeneralAgent prompt (modality="text").
#
# The prompt sections were written for the voice (Realtime) model. Rather than
# forking every section, text sessions get this block at the top plus a few
# phrase swaps; everything else (persona, flows, tools, guardrails) is shared.

TEXT_CHANNEL_PROMPT = """# CHANNEL: TEXT CHAT — HIGHEST PRIORITY

This conversation happens in a text chat. The user types and reads; nothing is
spoken or heard. This overrides any voice wording below:

- Wherever these instructions say speak, say, talk, hear, listen, voice or out
  loud, it means write in the chat.
- Write plain conversational text, like a message from a person. No headings,
  tables or bullet lists unless the user asks for them.
- Keep the length rules: short replies, ONE question at a time.
- Ignore pronunciation guidance and never explain how your name sounds.
- Tool order still applies: write your complete closing message first, then call
  `end_session` silently as the last action of the turn.
"""

# (voice wording, text wording) applied to the rendered prompt.
TEXT_PHRASE_SWAPS = (
    ("voice-based", "text-based"),
    ("SPEAK the complete closing sentence", "WRITE the complete closing message"),
    ("a spoken goodbye ALONE", "a written goodbye ALONE"),
    ("The user must always hear a real goodbye", "The user must always read a real goodbye"),
    ("without a spoken goodbye", "without a written goodbye"),
)


def apply_text_modality(prompt: str) -> str:
    for voice_text, chat_text in TEXT_PHRASE_SWAPS:
        prompt = prompt.replace(voice_text, chat_text)
    return TEXT_CHANNEL_PROMPT + "\n" + prompt
