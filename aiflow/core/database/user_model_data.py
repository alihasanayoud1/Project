from django.utils import timezone
from django.db import transaction

from aiflow.models import UserModelData, UserModelDataType


def get_user_data(user_id, data_type, slot_key="current"):
    return UserModelData.objects.filter(
        user_id=user_id,
        data_type=data_type,
        slot_key=str(slot_key),
    ).first()


def upsert_user_data(user_id, data_type, slot_key, data, metadata=None):
    return UserModelData.objects.update_or_create(
        user_id=user_id,
        data_type=data_type,
        slot_key=str(slot_key),
        defaults={
            "data": data,
            "metadata": metadata or {},
        },
    )[0]


def get_entity_data(user_id):
    entities = {}

    def merge_at_path(path, value):
        parts = path.split(".")
        current = entities
        for part in parts[:-1]:
            nested = current.get(part)
            if not isinstance(nested, dict):
                nested = {}
                current[part] = nested
            current = nested
        if isinstance(value, dict) and len(parts) == 1:
            nested = current.get(parts[-1])
            if not isinstance(nested, dict):
                nested = {}
                current[parts[-1]] = nested
            nested.update(value)
        else:
            current[parts[-1]] = value

    for row in UserModelData.objects.filter(
        user_id=user_id,
        data_type=UserModelDataType.ENTITY_MEMORY,
    ).only("slot_key", "data"):
        value = (row.data or {}).get("value")
        merge_at_path(row.slot_key, value)
    return entities


def get_entity_records(user_id):
    return {
        row.slot_key: {
            "value": (row.data or {}).get("value"),
            "modified_at": row.updated_at,
            "confidence": row.confidence,
            "approved": row.approved,
            "source": row.source,
        }
        for row in UserModelData.objects.filter(
            user_id=user_id,
            data_type=UserModelDataType.ENTITY_MEMORY,
        )
    }


def update_entity_fact(
    user_id,
    entity_path,
    value,
    *,
    confidence,
    approved,
    source="conversation",
):
    lookup = {
        "user_id": user_id,
        "data_type": UserModelDataType.ENTITY_MEMORY,
        "slot_key": entity_path,
    }
    with transaction.atomic():
        if value is None:
            deleted_count, _ = UserModelData.objects.filter(**lookup).delete()
            return {"updated": deleted_count > 0, "deleted": deleted_count > 0}

        defaults = {
            "data": {"value": value},
            "confidence": confidence,
            "source": source,
        }
        if approved is not None:
            defaults["approved"] = approved
        row, created = UserModelData.objects.update_or_create(
            **lookup,
            defaults=defaults,
        )
    return {
        "updated": True,
        "deleted": False,
        "created": created,
        "entity_path": row.slot_key,
        "modified_at": row.updated_at.isoformat(),
    }


def get_mind_state_data(user_id):
    row = get_user_data(user_id, UserModelDataType.MIND_STATE)
    return row.data if row and isinstance(row.data, dict) else {}


def save_mind_state_data(user_id, state, evidence, history):
    return upsert_user_data(
        user_id,
        UserModelDataType.MIND_STATE,
        "current",
        {
            "state": state,
            "evidence": evidence,
            "history": history,
        },
        {"updated_at": timezone.now().isoformat()},
    )


def save_goal_challenges(user_id, challenges):
    return upsert_user_data(
        user_id,
        UserModelDataType.GOAL_CHALLENGE,
        "current",
        challenges,
        {"updated_at": timezone.now().isoformat()},
    )


def sync_smart_event(event):
    return upsert_user_data(
        event.user_id,
        UserModelDataType.SMART_EVENT,
        event.pk,
        {
            "event_type": event.event_type,
            "status": event.status,
            "execute_at": event.execute_at.isoformat() if event.execute_at else None,
            "priority": event.priority,
            "payload": event.payload or {},
            "outcome": event.outcome,
            "recurrence_key": event.recurrence_key,
            "session_key": event.session.session_key if event.session_id else None,
        },
        {
            "created_at": event.created_at.isoformat() if event.created_at else None,
            "updated_at": event.updated_at.isoformat() if event.updated_at else None,
        },
    )
