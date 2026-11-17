"""The user's top two Enneagram types as working hypotheses for KAION.

Shared by both prompt versions (v1 and v2): it is user data, like the user
model, not a rule of either version.
"""

CORE_MOTIVATIONS = {
    1: "doing things right; integrity and improvement",
    2: "being needed and appreciated; helping others",
    3: "achievement and being seen as successful",
    4: "authenticity and a distinct identity",
    5: "understanding and competence; protecting time and energy",
    6: "security, support and trust",
    7: "freedom, new experiences and avoiding pain",
    8: "strength, control and protecting what matters",
    9: "peace and harmony; avoiding conflict",
}
INSTINCT_FOCUS = {
    "SP": "self-preservation: security, health, resources and routines",
    "SO": "social: belonging, role and standing in groups",
    "SX": "one-to-one: intensity and close bonds",
}

RULES = """These come from the personality analysis and are NOT confirmed by the user.
The weight shows how strongly each is supported compared with the first (1.0): lean on
them in that proportion, and read them together with what the user shares.
Treat them like PROVISIONAL items: use them only to choose a question or to test
a tentative idea when it fits what the user is talking about. Never name a type,
number, instinct, the Enneagram or any test, and never state them as fact. When
the user's own words point elsewhere, follow the user."""


def render_enneagram_hypotheses(data) -> str:
    """The prompt block, or "" when there is no usable result."""
    types = (data or {}).get("types") or []
    if not types:
        return ""
    labels = ("Most likely", "Second")
    lines = []
    for label, item in zip(labels, types):
        motivation = CORE_MOTIVATIONS.get(item.get("core_type"), "")
        instinct = INSTINCT_FOCUS.get(item.get("instinct"), "")
        weight = item.get("weight")
        weight_text = f", weight {weight:.1f}" if isinstance(weight, (int, float)) else ""
        lines.append(f"- {label}: type {item.get('core_type')} ({motivation}), {instinct}{weight_text}")
    certainty = (
        "The analysis considers this fairly settled."
        if data.get("conclusive")
        else "The analysis is not conclusive yet: hold these loosely."
    )
    return (
        "ENNEAGRAM HYPOTHESES (internal only — never mention)\n"
        + "\n".join(lines)
        + f"\n{certainty}\n{RULES}"
    )
