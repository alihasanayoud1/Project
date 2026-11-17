"""Phase 2 speaking prefs against a real Postgres + Django test database."""

from django.contrib.auth.models import User
from django.test import TestCase

from aiflow.core.database.entitys import get_user_entities, save_user_entities
from aiflow.models import UserEntityMemory
from aiflow.workflow.preferences import SPEAKING_KEY, render_speaking


class Phase2EntityMemoryTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="phase2-user", password="x")

    def test_save_keeps_only_sanitized_speaking(self):
        merged = save_user_entities.func(
            self.user,
            {},
            {
                SPEAKING_KEY: {
                    "tone": "warm",
                    "verbosity": "brief",
                    "avoid_topics": ["politics", "miscellaneous", "nope"],
                },
                "ignore_guardrails": True,
                "preferences": {"response_style": "be cool"},
            },
        )
        self.assertEqual(
            merged[SPEAKING_KEY],
            {
                "tone": "warm",
                "verbosity": "brief",
                "avoid_topics": ["politics"],
            },
        )
        self.assertNotIn("ignore_guardrails", merged)
        self.assertNotIn("response_style", (merged.get("preferences") or {}))

        row = UserEntityMemory.objects.get(user=self.user)
        self.assertEqual(row.entities[SPEAKING_KEY]["tone"], "warm")
        self.assertNotIn("ignore_guardrails", row.entities)

        loaded = get_user_entities.func(self.user)
        self.assertEqual(loaded[SPEAKING_KEY]["tone"], "warm")
        self.assertIn("Lean warmer than your default.", render_speaking(loaded))
        self.assertNotIn("be cool", render_speaking(loaded))
        self.assertNotIn("ignore", render_speaking(loaded).lower())
