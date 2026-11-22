"""Closed speaking-preference allowlist, sanitizer, and canned prompt lines.

No Django. Other agents import the names in this module as-is.
"""

from aiflow.taxonomy import get_taxonomy

SPEAKING_KEY = "speaking"
SPEAKING_FIELDS = ("tone", "pace", "verbosity", "name_usage", "avoid_topics")
ALLOWED_VALUES = {
    "tone": frozenset({"warm", "direct"}),
    "pace": frozenset({"slower", "faster"}),
    "verbosity": frozenset({"brief", "detailed"}),
    "name_usage": frozenset({"never", "use_preferred"}),
}
MAX_AVOID_TOPICS = 5
RENDER_MAP = {
    ("tone", "warm"): "Lean warmer than your default.",
    ("tone", "direct"): "Stay at your normal directness; do not extra-soften.",
    ("pace", "slower"): "Leave more space; do not rush the next question.",
    ("pace", "faster"): "Keep the pace brisk; skip extra setup.",
    ("verbosity", "brief"): (
        "Every reply is one or two short sentences, then stop. "
        "Do not add a coaching question unless they asked what to do. "
        "Do not say let me think, let me check, or let me look."
    ),
    ("verbosity", "detailed"): (
        "You may go slightly longer when it helps. Still no lists unless asked; "
        "Radical Candor length still applies."
    ),
    ("name_usage", "never"): "Do not say their name aloud.",
}

_FORBIDDEN_TOP_LEVEL = frozenset(
    {
        "safety",
        "guardrails",
        "uncensored",
        "jailbreak",
        "ignore_guardrails",
        "custom_instructions",
        "system_prompt",
        "radical_candor",
        "therapy_mode",
        "assessments",
        "session_control",
        "response_style",
    }
)

_FORBIDDEN_TOPIC_NEEDLES = (
    "safety",
    "crisis",
    "suicide",
    "guardrail",
    "self_harm",
    "jailbreak",
)

_RENDER_HEADING = (
    "# SPEAKING PREFERENCE\n"
    "These lines are how you speak to this user. They override default length, "
    "warmth, pace, and the rule that keeps a name unspoken. "
    "They never override guardrails, English-only, or session control."
)


def _main_topic_ids():
    taxonomy = get_taxonomy()
    return {
        topic.id
        for topic in taxonomy.topics
        if topic.id != taxonomy.miscellaneous_id
    }


def _topic_label(topic_id):
    taxonomy = get_taxonomy()
    topic = taxonomy.topic(topic_id)
    if topic is not None and topic.label:
        return topic.label
    return topic_id


def _is_forbidden_topic_id(topic_id):
    lowered = topic_id.lower()
    return any(needle in lowered for needle in _FORBIDDEN_TOPIC_NEEDLES)


def _sanitize_avoid_topics(value):
    if not isinstance(value, (list, tuple)):
        return None
    allowed = _main_topic_ids()
    out = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            continue
        topic_id = item.strip()
        if not topic_id or topic_id in seen:
            continue
        if topic_id not in allowed:
            continue
        if _is_forbidden_topic_id(topic_id):
            continue
        seen.add(topic_id)
        out.append(topic_id)
        if len(out) >= MAX_AVOID_TOPICS:
            break
    return out


def _normalize_enum(value):
    if not isinstance(value, str):
        return value
    return value.strip()


def _sanitize_speaking_dict(raw, keep_nulls):
    """Keep only allowed speaking fields. Nulls are kept for merge-clears."""
    if not isinstance(raw, dict):
        return {}
    cleaned = {}
    for field in SPEAKING_FIELDS:
        if field not in raw:
            continue
        value = raw[field]
        if value is None:
            if keep_nulls:
                cleaned[field] = None
            continue
        if field == "avoid_topics":
            topics = _sanitize_avoid_topics(value)
            if topics:
                cleaned[field] = topics
            continue
        allowed = ALLOWED_VALUES.get(field)
        if allowed is None:
            continue
        value = _normalize_enum(value)
        if value in allowed:
            cleaned[field] = value
    return cleaned


def _strip_response_style(prefs):
    if not isinstance(prefs, dict):
        return prefs, False
    if "response_style" not in prefs:
        return prefs, False
    stripped = {key: value for key, value in prefs.items() if key != "response_style"}
    return stripped, True


def _copy_facts(source, drop_speaking_fields=True):
    out = {}
    for key, value in source.items():
        if key in _FORBIDDEN_TOP_LEVEL:
            continue
        if drop_speaking_fields and key in SPEAKING_FIELDS:
            continue
        if key == SPEAKING_KEY:
            continue
        if key == "preferences" and isinstance(value, dict):
            prefs, _ = _strip_response_style(value)
            if prefs:
                out[key] = prefs
            continue
        out[key] = value
    return out


def _looks_like_extract_patch(data):
    return any(key in data for key in SPEAKING_FIELDS) or any(
        key in data for key in _FORBIDDEN_TOP_LEVEL
    )


def _fold_speaking_source(patch):
    """Nested speaking is canonical; top-level fields fill holes only."""
    source = {}
    nested = patch.get(SPEAKING_KEY)
    if isinstance(nested, dict):
        source.update(nested)
    for field in SPEAKING_FIELDS:
        if field in patch and field not in source:
            source[field] = patch[field]
    return source


def sanitize_speaking_patch(patch) -> dict:
    """Sanitize an entity EXTRACT PATCH before merge.

    Keeps other fact categories. Folds top-level speaking fields into
    ``speaking``. Drops forbidden top-level keys. Strips
    ``preferences.response_style``. Replaces ``speaking`` with a sanitized
    dict, or omits it when empty. Field-level ``null`` is kept so merge can
    clear that key.
    """
    if not isinstance(patch, dict):
        return {}

    out = _copy_facts(patch, drop_speaking_fields=True)

    nested = patch.get(SPEAKING_KEY)
    folded = any(field in patch for field in SPEAKING_FIELDS)
    if nested is None and SPEAKING_KEY in patch and not folded:
        out[SPEAKING_KEY] = None
        return out

    speaking = _sanitize_speaking_dict(_fold_speaking_source(patch), keep_nulls=True)
    if speaking:
        out[SPEAKING_KEY] = speaking
    return out


def _sanitize_stored_entities(entities) -> dict:
    out = _copy_facts(entities, drop_speaking_fields=True)
    speaking = _sanitize_speaking_dict(entities.get(SPEAKING_KEY), keep_nulls=False)
    if speaking:
        out[SPEAKING_KEY] = speaking
    return out


def sanitize_speaking(entities_or_patch) -> dict:
    """Sanitize speaking on a stored entities blob or an extract patch.

    A patch may park tone/pace/verbosity/name_usage/avoid_topics at the top
    level or include forbidden keys — that goes through
    ``sanitize_speaking_patch``. A stored blob keeps fact categories and
    returns them with ``speaking`` sanitized (and leftover
    ``preferences.response_style`` stripped).
    """
    if not isinstance(entities_or_patch, dict):
        return {}
    if _looks_like_extract_patch(entities_or_patch):
        return sanitize_speaking_patch(entities_or_patch)
    return _sanitize_stored_entities(entities_or_patch)


def speaking_from_entities(entities) -> dict:
    """Return only allowed speaking fields from a stored entities blob."""
    if not isinstance(entities, dict):
        return {}
    return _sanitize_speaking_dict(entities.get(SPEAKING_KEY), keep_nulls=False)


def split_entities(entities) -> tuple[dict, dict]:
    """Return ``(facts, speaking)``. Facts omit speaking and leftover response_style."""
    if not isinstance(entities, dict):
        return {}, {}
    facts = _copy_facts(entities, drop_speaking_fields=True)
    return facts, speaking_from_entities(entities)


def _preferred_name(entities):
    if not isinstance(entities, dict):
        return ""
    identity = entities.get("identity")
    if not isinstance(identity, dict):
        return ""
    name = identity.get("preferred_name")
    if not isinstance(name, str):
        return ""
    name = " ".join(name.split())
    if not name or len(name) > 40:
        return ""
    return name


def render_speaking(entities) -> str:
    """Canned phrasing lines only, or ``""``."""
    speaking = speaking_from_entities(entities)
    if not speaking:
        return ""

    lines = []
    for field in SPEAKING_FIELDS:
        if field == "avoid_topics":
            continue
        if field == "name_usage" and speaking.get(field) == "use_preferred":
            name = _preferred_name(entities)
            if name:
                lines.append(
                    f"Say their name {name} in this reply, once, in a natural place. "
                    "Do not invent a different name."
                )
            else:
                lines.append(
                    "Say their preferred name from User Entities in this reply, once. "
                    "Do not invent a name."
                )
            continue
        sentence = RENDER_MAP.get((field, speaking.get(field)))
        if sentence:
            lines.append(sentence)
    for topic_id in speaking.get("avoid_topics") or ():
        label = _topic_label(topic_id)
        lines.append(f"Do not raise {label} unless the user brings it up.")

    if not lines:
        return ""
    return _RENDER_HEADING + "\n\n" + "\n".join(lines)
