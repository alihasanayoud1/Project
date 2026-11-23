from channels.db import database_sync_to_async
from aiflow.models import UserEntityMemory
from aiflow.workflow.preferences import sanitize_speaking, sanitize_speaking_patch

def _coerce_user_id(user):
    if hasattr(user, "pk"):
        return user.pk
    try:
        return int(user)
    except (TypeError, ValueError):
        return None


# "preferred_name" is the only key the extraction prompt is allowed to write
# for the user's name, but the LLM has occasionally used "name" instead --
# fold that drift into the canonical key. "full_name" is a separate, unrelated
# field (written by a different code path) and is left untouched.
_IDENTITY_NAME_ALIAS = "name"


def _consolidate_identity_name(entities: dict) -> dict:
    identity = entities.get("identity")
    if not isinstance(identity, dict) or _IDENTITY_NAME_ALIAS not in identity:
        return entities

    identity = dict(identity)
    alias = identity.pop(_IDENTITY_NAME_ALIAS)
    if alias and not identity.get("preferred_name"):
        identity["preferred_name"] = alias

    entities = dict(entities)
    if identity:
        entities["identity"] = identity
    else:
        entities.pop("identity", None)

    return entities


def clean_entities(entities):
    """The normalised view of stored entities -- what the agent reads and what
    the entity-memory API exposes, so both stay identical."""
    return sanitize_speaking(_consolidate_identity_name(entities or {}))


@database_sync_to_async
def get_user_entities(user):
    user_id = _coerce_user_id(user)
    if user_id is None:
        return {}
    try:
        entity_obj = UserEntityMemory.objects.get(user_id=user_id)
    except UserEntityMemory.DoesNotExist:
        return {}
    return clean_entities(entity_obj.entities)


def _deep_merge_entities(current, new):
    """Merge new entities into current per-category, so updating one field in a
    category does not wipe its siblings. A null value clears that field/category."""
    merged = {
        key: (dict(value) if isinstance(value, dict) else value)
        for key, value in (current or {}).items()
    }

    # Fold the patch's own "name" first so a new name overrides the stored
    # preferred_name instead of losing to it.
    for key, value in _consolidate_identity_name(new or {}).items():
        if value is None:
            merged.pop(key, None)
            continue

        if isinstance(value, dict):
            base = merged.get(key)
            base = dict(base) if isinstance(base, dict) else {}
            for sub_key, sub_val in value.items():
                if sub_val is None:
                    base.pop(sub_key, None)
                else:
                    base[sub_key] = sub_val
            if base:
                merged[key] = base
            else:
                merged.pop(key, None)
        else:
            merged[key] = value

    return _consolidate_identity_name(merged)


@database_sync_to_async
def save_user_entities(user, current_entities, new_entities):
    merged = sanitize_speaking(
        _deep_merge_entities(
            current_entities, sanitize_speaking_patch(new_entities)
        )
    )
    if merged == (current_entities or {}):
        return current_entities

    user_id = _coerce_user_id(user)
    if user_id is None:
        return current_entities

    mem, _ = UserEntityMemory.objects.get_or_create(user_id=user_id)
    mem.entities = merged
    mem.save(update_fields=["entities", "updated_at"])
    return merged