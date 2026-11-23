"""Habits as topic starters (L2)."""

from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from aiflow.core.managers.continuity import (
    Candidate, decide_opening, naturalness_gate, temporal_relevance,
)
from aiflow.core.managers.session_context import (
    RECENT_LAYERS_FOR_NEUTRAL, _habit_candidates, recent_memory_layers,
)
from aiflow.models import EvidenceStatus, UserData, UserDataSource, UserDataType


class HabitCandidatesTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="habit-user", password="x")
        self.now = timezone.now()

    def _fact(self, key, value, days_ago=0, status=EvidenceStatus.CONFIRMED, version=1):
        row = UserData.objects.create(
            user=self.user, data_type=UserDataType.ENTITY_MEMORY, key=key, value=value,
            source=UserDataSource.MEMORY_EXTRACTOR, evidence_status=status, version=version,
        )
        UserData.objects.filter(pk=row.pk).update(updated_at=self.now - timedelta(days=days_ago))
        return row

    def test_recent_habit_is_a_candidate(self):
        row = self._fact("lifestyle.physical_activity", "started going to the gym", days_ago=3)
        [candidate] = _habit_candidates(self.user.id, self.now)
        self.assertEqual(candidate.kind, "habit")
        self.assertEqual(candidate.key, f"habit:{row.pk}:v1")
        self.assertIn("started going to the gym", candidate.text)

    def test_old_habit_is_a_routine_check_in_and_other_facts_are_not(self):
        row = self._fact("lifestyle.habits", "reads every night", days_ago=40)
        self._fact("professional.job", "nurse", days_ago=3)
        [candidate] = _habit_candidates(self.user.id, self.now)
        self.assertEqual(candidate.kind, "routine")
        self.assertEqual(candidate.key, f"routine:{row.pk}")

    def test_rejected_habit_is_not(self):
        self._fact("lifestyle.sleep", "sleeps 5 hours", days_ago=2, status=EvidenceStatus.REJECTED)
        self.assertEqual(_habit_candidates(self.user.id, self.now), [])

    def test_a_changed_habit_gets_a_new_key(self):
        row = self._fact("lifestyle.diet", "low carb", days_ago=3, version=3)
        [candidate] = _habit_candidates(self.user.id, self.now)
        self.assertEqual(candidate.key, f"habit:{row.pk}:v3")


class HabitScoringTest(TestCase):
    def test_not_followed_up_in_the_first_day(self):
        now = timezone.now()
        fresh = Candidate(key="habit:1:v1", kind="habit", text="gym", status="confirmed",
                          created_at=now - timedelta(hours=5))
        self.assertEqual(temporal_relevance(fresh, now), 0.2)

    def test_a_recent_habit_is_context_and_passes_the_gate(self):
        now = timezone.now()
        habit = Candidate(key="habit:1:v1", kind="habit", text="started going to the gym",
                          status="confirmed", created_at=now - timedelta(days=2))
        decision = decide_opening([habit], now)
        self.assertEqual(decision.strategy, "context_available")
        self.assertEqual(decision.gate_reason, "below_threshold")
        # Unlike a goal or theme, a habit has an open question to ask.
        self.assertEqual(naturalness_gate(habit, now), "")

    def test_a_habit_tied_to_a_goal_can_open(self):
        now = timezone.now()
        habit = Candidate(key="habit:1:v1", kind="habit", text="started going to the gym",
                          status="confirmed", goal_relevance=1.0, created_at=now - timedelta(days=2))
        self.assertEqual(decide_opening([habit], now).strategy, "continuity")


class FortyEightHourRuleTest(TestCase):
    """Flow strategy L2.3 and L5.1."""

    def setUp(self):
        self.user = User.objects.create_user(username="rule48-user", password="x")
        self.now = timezone.now()

    def _fact(self, key, value, hours_ago, version=1, data_type=UserDataType.ENTITY_MEMORY):
        row = UserData.objects.create(
            user=self.user, data_type=data_type, key=key, value=value,
            source=UserDataSource.MEMORY_EXTRACTOR, evidence_status=EvidenceStatus.CONFIRMED, version=version,
        )
        UserData.objects.filter(pk=row.pk).update(updated_at=self.now - timedelta(hours=hours_ago))
        return row

    def _opened(self, key, hours_ago):
        return {"strategy": "continuity", "thread": {"key": key},
                "decided_at": (self.now - timedelta(hours=hours_ago)).isoformat()}

    def test_habit_mentioned_in_the_last_48h_is_not_raised(self):
        self._fact("lifestyle.habits", "coffee three times a day", hours_ago=30)
        self.assertEqual(_habit_candidates(self.user.id, self.now), [])

    def test_habit_opened_with_in_the_last_48h_is_not_raised(self):
        row = self._fact("lifestyle.routines", "reads at 6am", hours_ago=24 * 40)
        decisions = [self._opened(f"routine:{row.pk}", hours_ago=20)]
        self.assertEqual(_habit_candidates(self.user.id, self.now, decisions), [])

    def test_routine_comes_back_after_48h(self):
        row = self._fact("lifestyle.routines", "reads at 6am", hours_ago=24 * 40)
        decisions = [self._opened(f"routine:{row.pk}", hours_ago=60)]
        [candidate] = _habit_candidates(self.user.id, self.now, decisions)
        self.assertEqual(candidate.kind, "routine")

    def test_a_followed_up_change_becomes_a_routine(self):
        row = self._fact("lifestyle.physical_activity", "gym 3x a week", hours_ago=24 * 5, version=2)
        decisions = [self._opened(f"habit:{row.pk}:v2", hours_ago=72)]
        [candidate] = _habit_candidates(self.user.id, self.now, decisions)
        self.assertEqual(candidate.kind, "routine")

    def test_recent_memory_layers(self):
        self._fact("lifestyle.sleep", "5 hours", hours_ago=10)                         # L2
        self._fact("k", {"statement": "s"}, hours_ago=5, data_type=UserDataType.OBSERVATION)  # L1
        self._fact("professional.job", "nurse", hours_ago=24 * 5)                      # too old
        layers = recent_memory_layers(self.user.id, self.now)
        self.assertEqual(layers, {"L1", "L2"})
        self.assertGreaterEqual(len(layers), RECENT_LAYERS_FOR_NEUTRAL)
