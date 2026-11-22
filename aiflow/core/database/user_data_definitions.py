"""The catalog of user data kinds (UserDataDefinition): a description,
metadata and a prompt priority for every entity field, user-model item type
and profile block, the same for every user.

default_definitions() builds it from the entity schema and the user-model
constants; its priorities are the code defaults (core/managers/
prompt_priority.py), so a fresh catalog changes nothing in the prompt.
sync_user_data_definitions() adds what is missing and refreshes metadata; it
never overwrites a description or a priority that was edited.
"""

import logging

from aiflow.core.managers.prompt_priority import (
    BLOCK_PRIORITY,
    BUCKET_PRIORITY,
    ENTITY_DEFAULT_PRIORITY,
    ENTITY_TIER_PRIORITY,
    GOAL_BONUS,
)
from aiflow.workflow import entity_schema

logger = logging.getLogger(__name__)

TIER_TEXT = {
    entity_schema.FIXED: "Fixed fact, does not change (never decays).",
    entity_schema.STATIC: "Stable fact, changes rarely (slow decay).",
    entity_schema.DYNAMIC: "Current fact, changes often; leaves the prompt after two half-lives without an update.",
}

SECTION_TEXT = {
    "validated": "confirmed by the user",
    "provisional": "inferred, not confirmed by the user",
    "profile": "from profiling, not confirmed by the user",
    "open_loops": "still open",
    "unknown": "status unknown",
}
SECTION_STATUSES = {
    "validated": ["confirmed"],
    "provisional": ["supported", "hypothesis"],
    "profile": ["supported", "hypothesis"],
    "open_loops": ["confirmed", "supported", "hypothesis"],
    "unknown": ["unknown"],
}

# (data_type, sections, description, metadata)
ITEM_TYPES = (
    ("goal_state", ("validated", "provisional", "unknown"),
     "A goal of the user, from Point A (now) to Point B (wanted), with the barrier and progress notes.",
     {"layer": "self_reported", "half_life_days": 90, "source": "session synthesis, add_user_data",
      "note": "a goal the user confirmed never decays"}),
    ("observation", ("validated", "provisional", "unknown"),
     "A pattern seen in what the user said or did, with the user's own words as evidence.",
     {"layer": "contextual", "half_life_days": 180, "source": "session synthesis, add_user_data"}),
    ("hypothesis", ("validated", "provisional", "profile", "unknown"),
     "A tentative explanation of a pattern; in the profile section, a facet scored low or high by profiling.",
     {"layer": "contextual / profiling", "half_life_days": 180,
      "source": "session synthesis, add_user_data, profiling service (profile_* keys)"}),
    ("goal_challenge", ("validated", "provisional"),
     "Goals, barriers and signals from the long-term goals agent, one item per title.",
     {"layer": "contextual", "source": "goals agent (UserProfile.goal_challenges)"}),
    ("open_loop", ("open_loops",),
     "Something planned, committed to, being tried or left unresolved, to follow up later.",
     {"layer": "contextual", "half_life_days": {"event": 3, "commitment": 7, "experiment": 10, "unresolved": 14},
      "source": "session synthesis, add_user_data"}),
    ("gap", ("unknown",),
     "Something important that is still unknown (e.g. Point A of a goal, strengths); filled through conversation.",
     {"layer": "", "source": "computed when the user model is loaded", "stored": False}),
)

# Kept in the catalog for completeness: not part of the user-model block, so
# their priority does not change the prompt (they have their own sections).
OTHER_TYPES = (
    ("smart_event", "A plan or event the user mentioned (smart events); trimmed with the smart events section.",
     {"layer": "self_reported", "source": "smart event system", "in_user_model_block": False}),
    ("kpi_result", "A KPI / NPS calculation from the backend; shown in the KPI section.",
     {"layer": "objective", "source": "KPI backend API", "in_user_model_block": False}),
)

BLOCKS = {
    "measured_profile": ("Clear tendencies from profiling (HEXACO, MBTI, conversation agent), trends and "
                         "everyday topics for the gaps.", {"source": "profiling service snapshot (Redis)"}),
    "enneagram": ("The two strongest Enneagram hypotheses, as tentative input.",
                  {"source": "local analysis, else the profiling snapshot"}),
    "insight_guidance": ("How to give insights: insight-ready (Scenario E) or not yet (Scenario D).",
                         {"source": "computed from the profile and Enneagram"}),
}

ADJUSTMENT = "base; ±5 for certainty and up to −10 as the item ages"


def default_definitions():
    """Every definition with its code-default priority."""
    rows = []
    for category, fields in entity_schema.SCHEMA.items():
        if category == "speaking":
            continue        # speaking preferences are rendered on their own, never trimmed
        for name, spec in fields.items():
            path = f"{category}.{name}"
            description = TIER_TEXT.get(spec.tier, "")
            if spec.hint:
                description = f"{spec.hint[0].upper()}{spec.hint[1:]}. {description}"
            rows.append({
                "kind": "entity", "section": "", "match": path,
                "priority": ENTITY_TIER_PRIORITY.get(spec.tier, ENTITY_DEFAULT_PRIORITY),
                "description": description,
                "metadata": {
                    "data_type": "entity_memory",
                    "category": category,
                    "tier": spec.tier,
                    "half_life_days": entity_schema.half_life_days(path),
                    "sensitive": spec.sensitive,
                    "layer": "self_reported",
                    "source": "memory extractor (conversation), user edits",
                    "legacy": not spec.in_prompt_lists,
                },
            })
    for data_type, sections, description, metadata in ITEM_TYPES:
        for section in sections:
            base = BUCKET_PRIORITY[section] + (GOAL_BONUS if data_type == "goal_state" else 0)
            rows.append({
                "kind": "item", "section": section, "match": data_type,
                "priority": base,
                "description": f"{description} ({SECTION_TEXT[section]}).",
                "metadata": {**metadata, "data_type": data_type, "evidence_status": SECTION_STATUSES[section],
                             "priority_use": ADJUSTMENT if data_type != "gap" else "as is"},
            })
    for data_type, description, metadata in OTHER_TYPES:
        rows.append({
            "kind": "item", "section": "", "match": data_type, "priority": 50,
            "description": description, "metadata": {**metadata, "data_type": data_type},
        })
    for name, (description, metadata) in BLOCKS.items():
        rows.append({
            "kind": "block", "section": "", "match": name, "priority": BLOCK_PRIORITY[name],
            "description": description, "metadata": {**metadata, "priority_use": "as is"},
        })
    return rows


def sync_user_data_definitions(model=None):
    """Adds the missing definitions and refreshes metadata. `model` lets a
    migration pass its historical model. Returns counts."""
    if model is None:
        from aiflow.models import UserDataDefinition as model
    counts = {"created": 0, "updated": 0}
    for row in default_definitions():
        obj, created = model.objects.get_or_create(
            kind=row["kind"], section=row["section"], match=row["match"],
            defaults={"priority": row["priority"], "description": row["description"], "metadata": row["metadata"]},
        )
        if created:
            counts["created"] += 1
            continue
        changed = []
        if obj.metadata != row["metadata"]:
            obj.metadata = row["metadata"]
            changed.append("metadata")
        if not obj.description:
            obj.description = row["description"]
            changed.append("description")
        if changed:
            obj.save(update_fields=changed + ["updated_at"])
            counts["updated"] += 1
    logger.info("User data definitions synced (%s)", counts)
    return counts


def user_data_definitions():
    """The active definitions as dicts for prompt_priority.PriorityRules."""
    from aiflow.models import UserDataDefinition

    return list(
        UserDataDefinition.objects.filter(is_active=True).values("kind", "section", "match", "priority")
    )
