"""Priority of each user-model item and entity fact in the realtime prompt.

When the prompt is over its token limit (MAX_PROMPT_TOKENS, 16,000 by
default), general_agent._build_prompt drops these units one by one, the
lowest priority first, instead of dropping the whole user model at once.

A priority is 0-100; higher stays longer. It is the same for every user:
the UserDataDefinition of that kind of data (admin: User data definitions)
gives it; without an active one the default below is used. For a user-model
item it is the base, adjusted for certainty and age. The thread the opening
decision chose is pinned at PINNED_PRIORITY, since the welcome talks about it.

Two passes (see _build_prompt):
1. before the current conversation's messages are cut: units below
   PROTECTED_PRIORITY;
2. as a last resort, after the last session summary: all the rest.

No database access, so it can be tested on its own.
"""

import copy
from dataclasses import dataclass

from aiflow.workflow import entity_schema

PRIORITY_MIN, PRIORITY_MAX = 0, 100
PINNED_PRIORITY = 100
PROTECTED_PRIORITY = 80

# Default by user-model section, before the adjustments in item_priority().
BUCKET_PRIORITY = {
    "validated": 70,
    "open_loops": 60,
    "provisional": 45,
    "profile": 35,
    "unknown": 25,
}
GOAL_BONUS = 20                 # a validated goal lands at 90, a provisional one at 65
CERTAINTY_SPREAD = 10           # ±5 around certainty 0.5
FADE_PENALTY = 10               # up to -10 as the item's weight decays

# Entity facts by tier: fixed facts (name, birth year) cost little and are
# needed in every session; dynamic ones (current projects, health) go first.
ENTITY_TIER_PRIORITY = {
    entity_schema.FIXED: 90,
    entity_schema.STATIC: 80,
    entity_schema.DYNAMIC: 60,
}
ENTITY_DEFAULT_PRIORITY = 70

# The blocks that follow the user model; each goes as one unit.
BLOCK_PRIORITY = {
    "measured_profile": 40,
    "enneagram": 35,
    "insight_guidance": 30,
}

# Sections rendered from the model (rejected, stale and closed never are).
PROMPT_BUCKETS = ("validated", "provisional", "profile", "open_loops", "unknown")


def _matches(pattern, value):
    """A pattern matches the value itself, anything under it (current ->
    current.projects) or, with a trailing *, any continuation (profile_*)."""
    if not pattern or not value:
        return False
    value = str(value)
    if pattern.endswith("*"):
        return value.startswith(pattern[:-1])
    return value == pattern or value.startswith(pattern + ".")


class PriorityRules:
    """The active UserDataDefinition rows, as dicts (kind, section, match,
    priority). The most specific matching rule wins: for an item, one on its
    key over one on its domain over one on its type; then one limited to a
    section; then the longest pattern; then an exact one over a wildcard."""

    def __init__(self, rules=()):
        self.rules = [
            {**rule, "match": str(rule.get("match") or "").strip()}
            for rule in rules or ()
            if isinstance(rule, dict) and rule.get("priority") is not None
            and str(rule.get("match") or "").strip()
        ]

    def _best(self, kind, values, section=""):
        """`values` are the item's fields, least specific first."""
        best, best_rank = None, None
        for rule in self.rules:
            if rule.get("kind") != kind:
                continue
            if rule.get("section") and rule["section"] != section:
                continue
            fields = [rank for rank, value in enumerate(values) if _matches(rule["match"], value)]
            if not fields:
                continue
            pattern = rule["match"]
            rank = (max(fields), bool(rule.get("section")), len(pattern.rstrip("*")), not pattern.endswith("*"))
            if best_rank is None or rank > best_rank:
                best, best_rank = rule, rank
        return None if best is None else _clamp(best["priority"])

    def for_item(self, item, bucket):
        return self._best("item", [item.get("type"), item.get("domain"), item.get("key")], bucket)

    def for_entity(self, path):
        return self._best("entity", [path])

    def for_block(self, name):
        return self._best("block", [name])


NO_RULES = PriorityRules()


@dataclass(frozen=True)
class PromptUnit:
    id: str             # "item:<bucket>:<index>", "entity:<path>" or "block:<name>"
    kind: str           # item | entity | block
    priority: int
    order: str = ""     # tie-break inside a priority: the older one goes first
    label: str = ""     # for the reduction report

    @property
    def sort_key(self):
        return (self.priority, self.order, self.id)


def _clamp(value):
    return max(PRIORITY_MIN, min(PRIORITY_MAX, int(round(value))))


def item_priority(item, bucket, pinned_item_ids=(), rules=NO_RULES):
    """Effective priority of one user-model item."""
    if item.get("type") != "gap" and item.get("item_id") is not None and item["item_id"] in pinned_item_ids:
        return PINNED_PRIORITY
    base = rules.for_item(item, bucket)
    if base is None:
        base = BUCKET_PRIORITY.get(bucket, 40) + (GOAL_BONUS if item.get("type") == "goal_state" else 0)
    if item.get("type") != "gap":
        certainty = item.get("certainty")
        if isinstance(certainty, (int, float)):
            base += CERTAINTY_SPREAD * (certainty - 0.5)
        weight = item.get("weight")
        if isinstance(weight, (int, float)):
            base -= FADE_PENALTY * (1 - max(0.0, min(1.0, weight)))
    # Only the pinned thread reaches 100.
    return min(_clamp(base), PINNED_PRIORITY - 1)


def entity_priority(path, rules=NO_RULES):
    """Effective priority of one entity fact (a flattened path)."""
    ruled = rules.for_entity(path)
    if ruled is not None:
        return ruled
    try:
        tier = entity_schema.tier(path)
    except Exception:
        tier = None
    return ENTITY_TIER_PRIORITY.get(tier, ENTITY_DEFAULT_PRIORITY)


def pinned_item_ids(opening):
    thread = (opening or {}).get("thread") or {}
    return {thread["item_id"]} if thread.get("item_id") is not None else set()


def annotate_priorities(model, pinned=(), rules=NO_RULES):
    """Sets item["prompt_priority"] on every prompt item (idempotent), so the
    renderer can list the highest first under its per-section line cap."""
    for bucket in PROMPT_BUCKETS:
        for item in (model or {}).get(bucket) or []:
            item["prompt_priority"] = item_priority(item, bucket, pinned, rules)
    return model


def flatten_facts(facts, prefix=""):
    """Leaf paths of the entities dict, as UserData stores them."""
    flat = {}
    for key, value in (facts or {}).items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            flat.update(flatten_facts(value, path))
        elif value not in (None, "", [], {}):
            flat[path] = value
    return flat


def prompt_units(model, facts, *, rules=NO_RULES, pinned=(), blocks=(), max_per_bucket=None):
    """Every droppable unit, lowest priority first. `facts` are the entity
    facts without the speaking preferences (preferences.split_entities).
    With max_per_bucket, only the items the renderer shows (the highest
    priorities of each section) are units: the others are never in the prompt."""
    units = []
    for bucket in PROMPT_BUCKETS:
        section = [
            PromptUnit(
                id=f"item:{bucket}:{index}", kind="item",
                priority=item_priority(item, bucket, pinned, rules),
                order=str(item.get("updated_at") or ""),
                label=f"{bucket}/{item.get('type')}:{item.get('item_id')}",
            )
            for index, item in enumerate((model or {}).get(bucket) or [])
        ]
        if max_per_bucket is not None:
            section = sorted(section, key=lambda u: u.priority, reverse=True)[:max_per_bucket]
        units.extend(section)
    for path in flatten_facts(facts):
        units.append(PromptUnit(
            id=f"entity:{path}", kind="entity",
            priority=entity_priority(path, rules), label=path,
        ))
    for name in blocks:
        ruled = rules.for_block(name)
        units.append(PromptUnit(
            id=f"block:{name}", kind="block", label=name,
            priority=ruled if ruled is not None else BLOCK_PRIORITY.get(name, 30),
        ))
    return sorted(units, key=lambda u: u.sort_key)


def model_without(model, dropped):
    """The model with the dropped items left out (same structure)."""
    if not isinstance(model, dict) or not dropped:
        return model
    kept = dict(model)
    for bucket in PROMPT_BUCKETS:
        kept[bucket] = [
            item for index, item in enumerate(model.get(bucket) or [])
            if f"item:{bucket}:{index}" not in dropped
        ]
    return kept


def entities_without(entities, dropped):
    """The entities dict without the dropped paths; emptied parents go too."""
    paths = [unit_id[len("entity:"):] for unit_id in dropped or () if unit_id.startswith("entity:")]
    if not paths or not isinstance(entities, dict):
        return entities
    pruned = copy.deepcopy(entities)
    for path in paths:
        parts = path.split(".")
        trail, node = [], pruned
        for part in parts[:-1]:
            trail.append((node, part))
            node = node.get(part) if isinstance(node, dict) else None
            if node is None:
                break
        if not isinstance(node, dict):
            continue
        node.pop(parts[-1], None)
        for parent, key in reversed(trail):
            if parent.get(key) in ({}, None):
                parent.pop(key, None)
            else:
                break
    return pruned
