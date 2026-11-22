"""Profiling results as items of the user model (Orchestration §2, the
profiling layer), so the user can confirm or reject them like any other item
(record_user_data_feedback) and the session-end synthesis can refer to them.

Each facet scored low or high in the profile snapshot is one hypothesis with
a fixed key (profile_<facet>). The user's decision always stands: a rejected
facet never comes back, a confirmed one stays when the profile changes.
"""

import logging

from django.db import transaction

from aiflow.core.database.user_data import _add_version, record_value, user_data_change
from aiflow.core.managers.measured_profile import (
    PROFILE_ITEM_DOMAIN,
    extreme_facets,
    facet_text,
    profile_item_key,
)
from aiflow.models import (
    EvidenceStatus,
    UserData,
    UserDataActor,
    UserDataChangeType,
    UserDataSource,
    UserDataType,
    UserModelLayer,
)

logger = logging.getLogger(__name__)

DEFAULT_CONFIDENCE = 0.6


def _confidence(snapshot):
    """Agreement between the questionnaires and the conversation agent, when
    the profiling service reports it; otherwise DEFAULT_CONFIDENCE."""
    values = []
    for data in ((snapshot or {}).get("agent") or {}).values():
        agreement = (data or {}).get("agreement") or {}
        if agreement.get("agrees") is True and isinstance(agreement.get("confidence"), (int, float)):
            values.append(agreement["confidence"])
    return round(sum(values) / len(values), 2) if values else DEFAULT_CONFIDENCE


def sync_profile_items(user_id, snapshot):
    """Create or update one item per low/high facet; archive the ones the
    profile no longer supports, unless the user confirmed them. Nothing is
    archived when the context endpoint did not answer. Returns counts."""
    counts = {"created_or_updated": 0, "archived": 0}
    if not snapshot:
        return counts
    context_ok = (snapshot.get("sources") or {}).get("context", "ok") == "ok"
    confidence = _confidence(snapshot)
    wanted = {}
    for facet in extreme_facets(snapshot):
        wanted[profile_item_key(facet["key"])] = {
            "statement": facet_text(facet),
            "domain": PROFILE_ITEM_DOMAIN,
            "facet": facet["key"],
            "level": facet["level"],
            "basis": "profiling",
        }
    with user_data_change(source=UserDataSource.PROFILING_SERVICE, changed_by=UserDataActor.SYSTEM), \
            transaction.atomic():
        for key, value in wanted.items():
            existing = UserData.objects.filter(user_id=user_id, data_type=UserDataType.HYPOTHESIS, key=key).first()
            if existing is not None and existing.evidence_status == EvidenceStatus.REJECTED:
                continue        # the user said no: never brought back
            _, changed = record_value(
                user_id, UserDataType.HYPOTHESIS, key, value,
                source=UserDataSource.PROFILING_SERVICE,
                evidence_status=EvidenceStatus.HYPOTHESIS,
                layer=UserModelLayer.PROFILING, confidence=confidence,
            )
            counts["created_or_updated"] += int(changed)
        if context_ok:
            stale = UserData.objects.filter(
                user_id=user_id, data_type=UserDataType.HYPOTHESIS, key__startswith="profile_",
                source=UserDataSource.PROFILING_SERVICE, is_active=True,
            ).exclude(key__in=list(wanted)).exclude(evidence_status=EvidenceStatus.CONFIRMED)
            for row in stale:
                row.is_active = False
                row.version += 1
                row.last_changed_by = UserDataActor.SYSTEM
                row.save()
                _add_version(row, UserDataChangeType.ARCHIVED, UserDataActor.SYSTEM,
                             "no longer low or high in the profile")
                counts["archived"] += 1
    if any(counts.values()):
        logger.info("Profile items synced (user_id=%s %s)", user_id, counts)
    return counts
