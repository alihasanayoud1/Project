"""Profiling results as user-model items (KAION, 19 Nov).

Run from the Project folder (the one that contains manage.py):

    python apply_profile_items.py

Safe to run twice: a change that is already in place is skipped. Afterwards:

    python manage.py migrate
    python manage.py test aiflow.tests.test_profile_items
"""

import os
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
os.chdir(os.path.join(ROOT, "aiflow"))


def edit(path, pairs):
    text = open(path, newline="").read()
    nl = "\r\n" if "\r\n" in text else "\n"
    for old, new in pairs:
        old, new = old.replace("\n", nl), new.replace("\n", nl)
        if new in text:
            continue                      # already applied
        if text.count(old) != 1:
            sys.exit(f"Stopped: {path} does not look as expected near:\n{old[:120]}")
        text = text.replace(old, new)
    open(path, "w", newline="").write(text)
    print("updated", path)


def write(path, text):
    if os.path.exists(path):
        print("exists ", path)
        return
    open(path, "w", newline="\n").write(text)
    print("created", path)


# --------------------------------------------------------------------------
# New source value + migration
# --------------------------------------------------------------------------

edit("models.py", [('''    SESSION_SYNTHESIS = "session_synthesis", "Session-end synthesis"
''', '''    SESSION_SYNTHESIS = "session_synthesis", "Session-end synthesis"
    PROFILING_SERVICE = "profiling_service", "Profiling service"
''')])

write("migrations/0117_userdata_source_profiling.py", '''from django.db import migrations, models

SOURCE_CHOICES = [
    ('memory_extractor', 'Memory extractor (conversation)'),
    ('kpi_backend', 'KPI backend API'),
    ('goals_agent', 'Long-term goals agent'),
    ('smart_event', 'Smart event system'),
    ('user_edit', 'User edit'),
    ('session_synthesis', 'Session-end synthesis'),
    ('profiling_service', 'Profiling service'),
]


class Migration(migrations.Migration):

    dependencies = [
        ('aiflow', '0116_userdataevidence_topic'),
    ]

    operations = [
        migrations.AlterField(
            model_name='userdata',
            name='source',
            field=models.CharField(choices=SOURCE_CHOICES, max_length=30),
        ),
        migrations.AlterField(
            model_name='userdataversion',
            name='source',
            field=models.CharField(choices=SOURCE_CHOICES, max_length=30),
        ),
    ]
''')

# --------------------------------------------------------------------------
# Sync: snapshot facets → UserData hypotheses
# --------------------------------------------------------------------------

write("core/database/profile_items.py", '''"""Profiling results as items of the user model (Orchestration §2, the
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
    with user_data_change(source=UserDataSource.PROFILING_SERVICE, changed_by=UserDataActor.SYSTEM), \\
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
''')

edit("core/external/profile_snapshot.py", [
('''    snapshot = normalize(bodies, statuses, user_id=user_id)
    store_snapshot(snapshot)
''', '''    snapshot = normalize(bodies, statuses, user_id=user_id)
    store_snapshot(snapshot)
    try:
        from aiflow.core.database.profile_items import sync_profile_items
        sync_profile_items(user_id, snapshot)
    except Exception:
        logger.exception("Profile items sync failed (user_id=%s)", user_id)
'''),
])

# --------------------------------------------------------------------------
# Session start: rejected facets out, no duplicate block
# --------------------------------------------------------------------------

edit("core/managers/measured_profile.py", [
('''from datetime import datetime, timedelta
''', '''import re
from datetime import datetime, timedelta
'''),
('''ACTIVITY_LOOKBACK_DAYS = 3''', '''# Profiling facets kept as user-model items (core/database/profile_items.py).
PROFILE_ITEM_DOMAIN = "profile_trait"


def profile_item_key(facet_key):
    return "profile_" + re.sub(r"[^a-z0-9]+", "_", str(facet_key).lower()).strip("_")


ACTIVITY_LOOKBACK_DAYS = 3'''),
('''def apply_profile(context, snapshot):
    """Adds the measured profile and the insight state to a session context.
    Scenario E.2: the early picture is offered only to an insight-ready user."""
    context["profile"] = measured_profile(snapshot)
    insight = insight_readiness(snapshot, context.get("enneagram"))''', '''def _model_profile_items(model):
    """(keys the user rejected, whether any profile item is in the model)."""
    rejected, present = set(), False
    for bucket, items in (model or {}).items():
        for item in items or []:
            if not str(item.get("key") or "").startswith("profile_"):
                continue
            if bucket == "rejected":
                rejected.add(item["key"])
            elif bucket in ("validated", "provisional", "profile"):
                present = True
    return rejected, present


def apply_profile(context, snapshot):
    """Adds the measured profile and the insight state to a session context.
    Facets the user rejected are left out. When the facets are already user
    model items they are not repeated in the MEASURED PROFILE block.
    Scenario E.2: the early picture is offered only to an insight-ready user."""
    rejected, in_model = _model_profile_items(context.get("model"))
    if snapshot and rejected:
        snapshot = {**snapshot, "facets": [
            f for f in snapshot.get("facets") or [] if profile_item_key(f["key"]) not in rejected
        ]}
    profile = measured_profile(snapshot)
    if profile and in_model:
        profile["facets"] = []
    context["profile"] = profile
    insight = insight_readiness(snapshot, context.get("enneagram"))'''),
])

edit("core/database/user_model.py", [
('''             "stale": [], "closed": []}
    goal_rows = []''', '''             "stale": [], "closed": [], "profile": []}
    goal_rows = []'''),
('''        elif row.data_type == UserDataType.OPEN_LOOP:
            model["open_loops"].append(entry)
        elif row.evidence_status == EvidenceStatus.CONFIRMED:''', '''        elif row.data_type == UserDataType.OPEN_LOOP:
            model["open_loops"].append(entry)
        elif entry["domain"] == "profile_trait" and row.evidence_status != EvidenceStatus.CONFIRMED:
            # From profiling, not yet confirmed by the user: its own section.
            model["profile"].append(entry)
        elif row.evidence_status == EvidenceStatus.CONFIRMED:'''),
])

edit("core/managers/session_context.py", [
('''        "model": {"validated": [], "provisional": [], "open_loops": [], "rejected": [], "unknown": [],
                  "stale": []},''', '''        "model": {"validated": [], "provisional": [], "open_loops": [], "rejected": [], "unknown": [],
                  "stale": [], "closed": [], "profile": []},'''),
])

# --------------------------------------------------------------------------
# Prompt (v1 and v2)
# --------------------------------------------------------------------------

for path in ("workflow/prompts/realtime/user_model.py", "workflow/prompts/realtime_v1/user_model.py"):
    edit(path, [
('''    ("open_loops", "OPEN LOOPS"),''', '''    ("profile", "PROFILE TENDENCIES (from profiling — provisional, never state as fact)"),
    ("open_loops", "OPEN LOOPS"),'''),
('''    elif item.get("domain") == "objective_link":
        label = "possible link with measured data"''', '''    elif item.get("domain") == "objective_link":
        label = "possible link with measured data"
    elif item.get("domain") == "profile_trait":
        label = "tendency the user confirmed" if item.get("status") == "confirmed" else "possible tendency"'''),
('''- Items the user rejected are not listed. Do not bring them back unless the user reopens the topic.''', '''- PROFILE TENDENCIES → from the user's profiling, not confirmed. Use them like PROVISIONAL items;
  if the user agrees or disagrees with one, record it with its item_id. Never name a test or trait.
- Items the user rejected are not listed. Do not bring them back unless the user reopens the topic.'''),
    ])

edit("workflow/prompts/measured_profile.py", [
('''Material: only the profiling tendencies under MEASURED PROFILE and the two Enneagram''',
 '''Material: only the profiling tendencies (PROFILE TENDENCIES or MEASURED PROFILE) and the two Enneagram'''),
])

# --------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------

write("tests/test_profile_items.py", '''"""Profiling facets as user-model items the user can confirm or reject."""

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from aiflow.core.database.profile_items import sync_profile_items
from aiflow.core.database.user_model import load_user_model
from aiflow.core.managers.measured_profile import apply_profile, profile_item_key
from aiflow.models import EvidenceStatus, UserData, UserDataType


def snapshot(*facets, context="ok"):
    return {
        "user_id": 1, "sources": {"context": context},
        "facets": [{"key": key, "dimension": key.split(":")[1], "name": key.split(":")[2], "level": level}
                   for key, level in facets],
        "agent": {"brain_dominance": {"agreement": {"agrees": True, "confidence": 0.87}}},
    }


PERFECTIONISM = "HEXACO:CONSCIENTIOUSNESS:PERFECTIONISM"
PATIENCE = "HEXACO:AGREEABLENESS:PATIENCE"


class ProfileItemsSyncTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="profile-items", password="x")

    def _row(self, facet):
        return UserData.objects.get(user=self.user, data_type=UserDataType.HYPOTHESIS, key=profile_item_key(facet))

    def test_low_and_high_facets_become_hypotheses(self):
        sync_profile_items(self.user.id, snapshot((PERFECTIONISM, "HIGH"), (PATIENCE, "LOW")))
        row = self._row(PERFECTIONISM)
        self.assertEqual(row.evidence_status, EvidenceStatus.HYPOTHESIS)
        self.assertEqual(row.value["statement"], "is thorough and cares about every detail")
        self.assertEqual(row.confidence, 0.87)
        model = load_user_model(self.user.id)
        self.assertEqual(len(model["profile"]), 2)
        self.assertFalse([i for i in model["provisional"] if i["key"].startswith("profile_")])

    def test_unchanged_profile_writes_no_new_version(self):
        sync_profile_items(self.user.id, snapshot((PERFECTIONISM, "HIGH")))
        version = self._row(PERFECTIONISM).version
        sync_profile_items(self.user.id, snapshot((PERFECTIONISM, "HIGH")))
        self.assertEqual(self._row(PERFECTIONISM).version, version)

    def test_rejected_facet_is_not_brought_back(self):
        sync_profile_items(self.user.id, snapshot((PERFECTIONISM, "HIGH")))
        UserData.objects.filter(pk=self._row(PERFECTIONISM).pk).update(evidence_status=EvidenceStatus.REJECTED)
        sync_profile_items(self.user.id, snapshot((PERFECTIONISM, "HIGH")))
        self.assertEqual(self._row(PERFECTIONISM).evidence_status, EvidenceStatus.REJECTED)

    def test_facet_no_longer_extreme_is_archived_unless_confirmed(self):
        sync_profile_items(self.user.id, snapshot((PERFECTIONISM, "HIGH"), (PATIENCE, "LOW")))
        UserData.objects.filter(pk=self._row(PATIENCE).pk).update(evidence_status=EvidenceStatus.CONFIRMED)
        sync_profile_items(self.user.id, snapshot())
        self.assertFalse(self._row(PERFECTIONISM).is_active)
        self.assertTrue(self._row(PATIENCE).is_active)
        confirmed = [i for i in load_user_model(self.user.id)["validated"] if i["key"] == profile_item_key(PATIENCE)]
        self.assertEqual(len(confirmed), 1)

    def test_failed_context_archives_nothing(self):
        sync_profile_items(self.user.id, snapshot((PERFECTIONISM, "HIGH")))
        sync_profile_items(self.user.id, snapshot(context="http_500"))
        self.assertTrue(self._row(PERFECTIONISM).is_active)


class ApplyProfileTest(SimpleTestCase):
    def test_rejected_facet_leaves_the_profile_and_insight(self):
        snap = snapshot((PERFECTIONISM, "HIGH"))
        context = {
            "model": {"rejected": [{"key": profile_item_key(PERFECTIONISM)}]},
            "enneagram": {"types": [{"core_type": 6, "weight": 1.0}]},
            "offer_initial_synthesis": True,
        }
        apply_profile(context, snap)
        self.assertFalse(context["insight"]["ready"])
        self.assertEqual(context["profile"]["facets"], [])

    def test_facets_in_the_model_are_not_repeated(self):
        context = {"model": {"profile": [{"key": profile_item_key(PERFECTIONISM)}]}, "enneagram": None}
        apply_profile(context, snapshot((PERFECTIONISM, "HIGH")))
        self.assertEqual(context["profile"]["facets"], [])
''')

print("\nDone. Next: python manage.py migrate  and  python manage.py test aiflow.tests.test_profile_items")
