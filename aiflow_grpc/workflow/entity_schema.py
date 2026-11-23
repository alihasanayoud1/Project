"""The self-reported facts KAION keeps about a user, defined once.

Mirrors the SELF REPORTED columns of "OBSERVED DATA_Bozhidar schematic
visualization.xlsx" (topicStarter/):

    fixed   what cannot be undone (place of birth, ever married, children…).
            Never decays; an extractor "no longer true" never clears it, only
            a user edit corrects it.
    static  changes slowly (job, city, values, long-term goals…). Decays over
            about a year.
    dynamic changes often (health, current projects, vacation plans…). Decays
            in days to weeks and leaves the realtime prompt once stale.

Everything that lists or checks entity keys reads them from here: the
extraction prompt, the session-end synthesis prompt, the add_user_data tool
and its validation (ENTITY_FIELDS), the UserData mirror (layer / half-life)
and the realtime prompt. No Django imports.
"""

from dataclasses import dataclass
from datetime import date

FIXED, STATIC, DYNAMIC = "fixed", "static", "dynamic"
STATIC_HALF_LIFE_DAYS = 365
# A dynamic fact leaves the realtime prompt once its weight
# (0.5 ** (age / half_life)) drops below this: after two half-lives.
STALE_WEIGHT = 0.25


@dataclass(frozen=True)
class Field:
    tier: str
    hint: str = ""             # shown to the extractor, a few words
    sensitive: bool = False    # health, gender, disability, addictions…
    half_life_days: float | None = None
    in_prompt_lists: bool = True  # False: accepted, but not advertised (legacy)


# category -> field -> Field. Order is the order the prompts list them.
SCHEMA: dict[str, dict[str, Field]] = {
    "identity": {
        "preferred_name": Field(FIXED, in_prompt_lists=False),
        "birth_year": Field(FIXED, "number; from a stated age: TODAY's year minus the age"),
        "age": Field(FIXED, in_prompt_lists=False),  # legacy, before birth_year
        "gender": Field(FIXED, "only as the user describes themselves, in their words", sensitive=True),
        "nationality": Field(FIXED),
        "birthplace": Field(FIXED),
    },
    "personal": {
        "ever_married": Field(FIXED, "yes"),
        "ever_divorced": Field(FIXED, "yes"),
        "children": Field(FIXED, 'list of {"relation": "daughter|son|child", "birth_year": n, '
                                 '"note": "e.g. adopted, passed away"}; always the full list'),
        "siblings": Field(FIXED, "few words, e.g. two older brothers, one passed away"),
        "parents": Field(FIXED, "few words, e.g. mother alive, father passed away"),
        "adopted": Field(FIXED, "yes, if the user themself was adopted"),
        "marital_status": Field(STATIC),
        "partner": Field(STATIC, "current partner(s), few words"),
        "family": Field(STATIC, "who they live with / current family structure"),
        "long_term_relationships": Field(STATIC),
    },
    "health": {
        "permanent_condition": Field(FIXED, "permanent disability, missing limb, wheelchair user",
                                     sensitive=True),
        "addictions": Field(STATIC, sensitive=True),
        "condition": Field(DYNAMIC, "current health issue", sensitive=True, half_life_days=30),
        "body": Field(DYNAMIC, "weight / fitness as the user states it", sensitive=True,
                      half_life_days=60),
    },
    "achievements": {
        "notable": Field(FIXED, "medal, record, high office, other lifetime achievements"),
        "long_term_successes": Field(STATIC),
        "long_term_failures": Field(STATIC),
    },
    # What works for the user (Orchestration: first-session discovery,
    # strengths and resources). Used with barriers in developmental logic.
    "resources": {
        "strengths": Field(STATIC, "what the user says they are good at, or a quality they rely on"),
        "support": Field(STATIC, "people or groups the user can lean on"),
        "what_helps": Field(STATIC, "what helped them through difficulties or worked before"),
    },
    "education": {
        "degree": Field(FIXED, "add to it, never replace (e.g. BSc, then MSc)"),
        "field_of_study": Field(FIXED),
        "current_studies": Field(STATIC, "university, PhD in progress"),
    },
    "professional": {
        "job": Field(STATIC),
        "company": Field(STATIC),
        "skills": Field(STATIC),
        "career_aspirations": Field(STATIC),
    },
    "location": {
        "country": Field(STATIC),
        "city": Field(STATIC),
    },
    "inner": {
        "values": Field(STATIC),
        "meaning": Field(STATIC, "sense of meaning / purpose"),
        "dreams": Field(STATIC, "long-term cravings and dreams"),
        "long_term_barriers": Field(STATIC),
        "long_term_stressors": Field(STATIC),
    },
    "lifestyle": {
        "habits": Field(STATIC),
        "routines": Field(STATIC),
        "food_preferences": Field(STATIC, "favourite foods, eating habits"),
        "physical_activity": Field(DYNAMIC, "sports and activities", half_life_days=30),
        "diet": Field(DYNAMIC, "current diet / regime", half_life_days=30),
        "sleep": Field(DYNAMIC, half_life_days=30),
        "daily_activities": Field(DYNAMIC, "daily activities, routes, logistics", half_life_days=21),
        "leisure": Field(DYNAMIC, half_life_days=30),
        "other": Field(STATIC, in_prompt_lists=False),
        "other_routines": Field(STATIC, in_prompt_lists=False),
    },
    "interests": {
        "interests": Field(STATIC),
        "hobbies": Field(STATIC),
        "enduring_interests": Field(STATIC, in_prompt_lists=False),
        "recent": Field(DYNAMIC, "new / passing interests and habits", half_life_days=30),
    },
    "current": {
        "short_term_goals": Field(DYNAMIC, half_life_days=30),
        "challenges": Field(DYNAMIC, "daily challenges and obstacles", half_life_days=14),
        "stressors": Field(DYNAMIC, "short-term stress factors", half_life_days=14),
        "projects": Field(DYNAMIC, half_life_days=60),
        "courses": Field(DYNAMIC, "courses, short-term learning", half_life_days=60),
        "career_moves": Field(DYNAMIC, "smaller career moves, new responsibilities", half_life_days=60),
        "vacation_plans": Field(DYNAMIC, half_life_days=30),
        "relationships": Field(DYNAMIC, "short-term relationships", half_life_days=30),
        "successes": Field(DYNAMIC, "everyday successes", half_life_days=14),
        "setbacks": Field(DYNAMIC, "everyday failures", half_life_days=14),
    },
    "goals": {
        name: Field(STATIC, in_prompt_lists=False)
        for name in ("goal", "goals", "current_goal", "focus", "what_to_achieve",
                     "what_user_wants_to_work_on")
    },
    "preferences": {
        "language": Field(STATIC),
        "technical_level": Field(STATIC),
    },
    "constraints": {
        "schedule": Field(STATIC),
        "availability": Field(STATIC),
    },
    # Phrasing preferences: closed enums, sanitized in preferences.py.
    "speaking": {
        name: Field(STATIC, in_prompt_lists=False)
        for name in ("tone", "pace", "verbosity", "name_usage", "avoid_topics")
    },
}

# Categories with their own path elsewhere (goals → goal_state, speaking →
# preferences.py): not listed as plain facts to extract.
SPECIAL_CATEGORIES = ("goals", "speaking")

ENTITY_FIELDS: dict[str, set[str]] = {
    category: set(fields) for category, fields in SCHEMA.items()
}


def field(path: str) -> Field | None:
    parts = str(path or "").split(".")
    if len(parts) < 2:
        return None
    return SCHEMA.get(parts[0], {}).get(parts[1])


# field name -> its category. Field names are unique across categories, so a
# key with the wrong category ("family.children") still points at one field.
_FIELD_CATEGORY: dict[str, str] = {
    name: category for category, fields in SCHEMA.items() for name in fields
}


def resolve_key(path: str) -> str | None:
    """The canonical "category.field" for a key, or None if unknown.

    An exact key is returned as is. A key whose field exists under another
    category ("family.children", "children") is mapped to that field
    ("personal.children"), since the realtime model often guesses the
    category from the topic."""
    text = str(path or "").strip().lower().replace(" ", "_")
    parts = text.split(".")
    if len(parts) == 2 and parts[1] in SCHEMA.get(parts[0], {}):
        return text
    name = parts[-1] if parts else ""
    if len(parts) <= 2 and name in _FIELD_CATEGORY:
        return f"{_FIELD_CATEGORY[name]}.{name}"
    return None


def tier(path: str) -> str:
    spec = field(path)
    return spec.tier if spec else STATIC


def half_life_days(path: str) -> float | None:
    """None for fixed facts (no decay)."""
    spec = field(path)
    if spec is None:
        return STATIC_HALF_LIFE_DAYS
    if spec.tier == FIXED:
        return None
    if spec.tier == DYNAMIC:
        return spec.half_life_days or 30
    return spec.half_life_days or STATIC_HALF_LIFE_DAYS


def is_stale(path: str, age_days: float) -> bool:
    """A dynamic fact old enough to leave the realtime prompt. Only dynamic
    facts go stale: a slow-changing fact is still the best we know."""
    spec = field(path)
    if spec is None or spec.tier != DYNAMIC:
        return False
    life = half_life_days(path)
    return 0.5 ** (max(0.0, age_days) / life) < STALE_WEIGHT


def is_sensitive(path: str) -> bool:
    spec = field(path)
    return bool(spec and spec.sensitive)


def protect_fixed(patch: dict) -> dict:
    """Drop the extractor's nulls on fixed facts: what cannot be undone is
    never cleared by "no longer true". A correction comes as a new value, and
    removing one stays possible through a user edit (apply_user_edit)."""
    if not isinstance(patch, dict):
        return patch
    out = {}
    for category, value in patch.items():
        if value is None and any(f.tier == FIXED for f in SCHEMA.get(category, {}).values()):
            if all(f.tier == FIXED for f in SCHEMA.get(category, {}).values()):
                continue  # clearing a whole fixed-only category
            out[category] = {
                name: None for name, spec in SCHEMA[category].items() if spec.tier != FIXED
            }
            continue
        if isinstance(value, dict):
            value = {
                name: sub for name, sub in value.items()
                if not (sub is None and tier(f"{category}.{name}") == FIXED)
            }
            if not value:
                continue
        out[category] = value
    return out


# --------------------------------------------------------------------------
# Prompt text
# --------------------------------------------------------------------------

_TIER_TITLES = {
    FIXED: "FIXED (cannot be undone; never clear, only correct)",
    STATIC: "STATIC (changes slowly)",
    DYNAMIC: "DYNAMIC (current; changes often)",
}


def extraction_field_lines() -> str:
    """Field list for the extraction prompt, grouped by tier. Sensitive
    fields are marked with *. Braces are doubled for str.format templates."""
    lines = []
    for tier_name in (FIXED, STATIC, DYNAMIC):
        lines.append(f"{_TIER_TITLES[tier_name]}:")
        for category, fields in SCHEMA.items():
            if category in SPECIAL_CATEGORIES:
                continue
            names = [
                name + ("*" if spec.sensitive else "") + (f" ({spec.hint})" if spec.hint else "")
                for name, spec in fields.items()
                if spec.tier == tier_name and spec.in_prompt_lists
            ]
            if names:
                lines.append(f"- {category}: " + "; ".join(names))
    return "\n".join(lines).replace("{", "{{").replace("}", "}}")


def key_list(separator: str = "; ") -> str:
    """Compact "category.a|b|c; …" list for a tool description or the
    synthesis prompt. Braces are not used."""
    parts = []
    for category, fields in SCHEMA.items():
        if category in SPECIAL_CATEGORIES:
            continue
        names = [name for name, spec in fields.items() if spec.in_prompt_lists]
        if names:
            parts.append(f"{category}.{'|'.join(names)}")
    return separator.join(parts)


# --------------------------------------------------------------------------
# Realtime prompt rendering
# --------------------------------------------------------------------------

_PROMPT_ORDER = (FIXED, STATIC, DYNAMIC)


def _years_since(birth_year, today: date) -> int | None:
    try:
        year = int(str(birth_year).strip()[:4])
    except (TypeError, ValueError):
        return None
    years = today.year - year
    return years if 0 <= years < 130 else None


def _short(value, today: date) -> str:
    if isinstance(value, dict):
        if "relation" in value or "birth_year" in value:
            age = _years_since(value.get("birth_year"), today)
            text = str(value.get("relation") or "child")
            if age is not None:
                text += f" ~{age}"
            if value.get("note"):
                text += f" ({value['note']})"
            return text
        return ", ".join(f"{k} {_short(v, today)}" for k, v in value.items() if v not in (None, "", [], {}))
    if isinstance(value, (list, tuple)):
        return ", ".join(_short(v, today) for v in value if v not in (None, "", [], {}))
    return str(value)


def render_facts(facts: dict, today: date | None = None) -> str:
    """Compact fact lines for the realtime prompt: one line per category,
    fixed and static first, then what is current. birth_year is shown as an
    age. Sensitive facts are tagged [private]."""
    today = today or date.today()
    rows = []  # (tier order, schema order, line)
    category_order = {name: index for index, name in enumerate(SCHEMA)}
    any_private = False

    for category, value in (facts or {}).items():
        if category in SPECIAL_CATEGORIES and category == "speaking":
            continue
        if value in (None, "", [], {}):
            continue
        if not isinstance(value, dict):
            rows.append((1, category_order.get(category, 99), f"- {category}: {_short(value, today)}"))
            continue

        by_tier = {name: [] for name in _PROMPT_ORDER}
        for name, sub in value.items():
            if sub in (None, "", [], {}):
                continue
            path = f"{category}.{name}"
            if name == "age" and "birth_year" in value:
                continue
            if name == "birth_year":
                age = _years_since(sub, today)
                text = f"age ~{age}" if age is not None else f"born {sub}"
            else:
                text = f"{name.replace('_', ' ')} {_short(sub, today)}"
            if is_sensitive(path):
                text += " [private]"
                any_private = True
            by_tier[tier(path)].append(text)

        for tier_index, tier_name in enumerate(_PROMPT_ORDER):
            if by_tier[tier_name]:
                label = f"{category} (now)" if tier_name == DYNAMIC else category
                rows.append((
                    tier_index, category_order.get(category, 99),
                    f"- {label}: " + "; ".join(by_tier[tier_name]),
                ))

    if not rows:
        return ""
    rows.sort(key=lambda row: (row[0], row[1]))
    lines = [row[2] for row in rows]
    if any_private:
        lines.append("[private] = never raise it yourself; use it only if the user brings it up.")
    return "\n".join(lines)
