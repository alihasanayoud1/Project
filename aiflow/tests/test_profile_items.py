"""Profiling facets as user-model items the user can confirm or reject."""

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
