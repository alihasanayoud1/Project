"""Faded items leave the prompt; expired open loops are archived."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from aiflow.core.database.user_model import (
    archive_expired_open_loops, item_weight, load_user_model,
)
from aiflow.models import (
    EvidenceStatus, UserData, UserDataChangeType, UserDataSource, UserDataType, UserDataVersion,
)
from aiflow.workflow.prompts.realtime.user_model import render_user_model


class DecayTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="decay-user", password="x")
        self.now = timezone.now()

    def _item(self, data_type, key, value, *, days_ago, half_life, status=EvidenceStatus.SUPPORTED):
        row = UserData.objects.create(
            user=self.user, data_type=data_type, key=key, value=value,
            source=UserDataSource.SESSION_SYNTHESIS, evidence_status=status, half_life_days=half_life,
        )
        UserData.objects.filter(pk=row.pk).update(updated_at=self.now - timedelta(days=days_ago))
        row.refresh_from_db()
        return row

    def test_weights(self):
        old_goal = self._item(UserDataType.GOAL_STATE, "lead", {"goal": "Lead a team"},
                              days_ago=400, half_life=90, status=EvidenceStatus.CONFIRMED)
        self.assertEqual(item_weight(old_goal, self.now), 1.0)
        upcoming = self._item(UserDataType.OPEN_LOOP, "trip",
                              {"description": "trip", "kind": "event",
                               "due_date": (self.now + timedelta(days=5)).isoformat()},
                              days_ago=30, half_life=3, status=EvidenceStatus.CONFIRMED)
        self.assertEqual(item_weight(upcoming, self.now), 1.0)
        recent = self._item(UserDataType.HYPOTHESIS, "h", {"statement": "h"}, days_ago=10, half_life=180)
        self.assertGreater(item_weight(recent, self.now), 0.9)

    def test_faded_items_leave_the_prompt_but_stay_stored(self):
        self._item(UserDataType.OPEN_LOOP, "old_interview",
                   {"description": "job interview", "kind": "event",
                    "due_date": (self.now - timedelta(days=10)).isoformat()},
                   days_ago=12, half_life=3, status=EvidenceStatus.CONFIRMED)
        self._item(UserDataType.OBSERVATION, "fresh", {"statement": "plans the week ahead"},
                   days_ago=2, half_life=180)
        self._item(UserDataType.GOAL_STATE, "old_goal", {"goal": "Learn Spanish"},
                   days_ago=400, half_life=90, status=EvidenceStatus.CONFIRMED)

        model = load_user_model(self.user.id, now=self.now)
        self.assertEqual([i["text"] for i in model["stale"]], ["job interview"])
        self.assertEqual(model["open_loops"], [])
        text = render_user_model(model)
        self.assertNotIn("job interview", text)
        self.assertIn("plans the week ahead", text)
        self.assertIn("Learn Spanish", text)   # a confirmed goal always stays

    def test_expired_open_loops_are_archived_with_a_version(self):
        old = self._item(UserDataType.OPEN_LOOP, "old", {"description": "try earlier bedtime",
                                                          "kind": "commitment"},
                         days_ago=40, half_life=7, status=EvidenceStatus.CONFIRMED)
        recent = self._item(UserDataType.OPEN_LOOP, "recent", {"description": "start journaling",
                                                                "kind": "commitment"},
                            days_ago=3, half_life=7, status=EvidenceStatus.CONFIRMED)
        self.assertEqual(archive_expired_open_loops(now=self.now), 1)
        old.refresh_from_db(); recent.refresh_from_db()
        self.assertFalse(old.is_active)
        self.assertTrue(recent.is_active)
        self.assertTrue(UserDataVersion.objects.filter(
            user_data=old, change_type=UserDataChangeType.ARCHIVED, reason="open loop expired",
        ).exists())
