"""The three classification callers share one chat-text builder."""

import os
from unittest.mock import patch

from django.test import SimpleTestCase

from aiflow.core.managers.classification import (
    build_classification_text,
    classify_conversation,
)
from aiflow.workflow.prompts.base.analyze_prompt import prompt


class ClassificationTextTest(SimpleTestCase):
    def test_drops_greeting_and_harmful_rows_and_keeps_get_to_know_you(self):
        messages = [
            {
                "user_text": "opening hello",
                "assistant_text": "welcome in",
                "is_harmful": False,
                "is_gettoknowyou": False,
            },
            {
                "user_text": "my name is Sam",
                "assistant_text": "hi Sam",
                "is_harmful": False,
                "is_gettoknowyou": True,
            },
            {
                "user_text": "harmful request",
                "assistant_text": "refused",
                "is_harmful": True,
                "is_gettoknowyou": False,
            },
            {
                "user_text": "I started a walking route",
                "assistant_text": "how did it go",
                "is_harmful": False,
            },
        ]

        text = build_classification_text(messages)

        self.assertNotIn("opening hello", text)
        self.assertNotIn("welcome in", text)
        self.assertNotIn("harmful request", text)
        self.assertNotIn("refused", text)
        self.assertIn("User: my name is Sam\nAssistant: hi Sam\n\n", text)
        self.assertIn(
            "User: I started a walking route\nAssistant: how did it go\n\n",
            text,
        )
        self.assertLess(text.index("my name is Sam"), text.index("walking route"))

    def test_greeting_only_and_empty_history_produce_no_text(self):
        self.assertEqual(build_classification_text(None), "")
        self.assertEqual(build_classification_text([]), "")
        self.assertEqual(
            build_classification_text(
                [{"user_text": "hi", "assistant_text": "hello"}]
            ),
            "",
        )

    def test_classify_conversation_builds_from_messages(self):
        messages = [
            {"user_text": "opening hello", "assistant_text": "welcome in"},
            {"user_text": "work was hard", "assistant_text": "tell me more"},
        ]
        with patch.dict(os.environ, {"TOPIC_CLASSIFIER_ENABLED": "true"}):
            with patch(
                "aiflow.core.managers.classification._analyzer.analyze_history",
                return_value=None,
            ) as analyze:
                payload, classification = classify_conversation(
                    "User: SHOULD NOT APPEAR\n",
                    messages,
                )

        self.assertEqual(payload, {})
        self.assertIsNone(classification)
        analyze.assert_called_once()
        sent = analyze.call_args[0][0]
        self.assertEqual(sent, build_classification_text(messages))
        self.assertNotIn("SHOULD NOT APPEAR", sent)
        self.assertNotIn("opening hello", sent)
        self.assertIn("work was hard", sent)

    def test_classify_conversation_payload_lists_every_kept_topic(self):
        raw = {
            "detail_level": "medium",
            "topics": [
                {
                    "id": "health",
                    "confidence": 0.95,
                    "primary": True,
                    "feeling": "negative",
                },
                {
                    "id": "education_learning",
                    "confidence": 0.58,
                    "feeling": "neutral",
                },
                {
                    "id": "finance_money",
                    "confidence": 0.10,
                    "feeling": "negative",
                },
            ],
            "subtopics": [
                {"id": "mental_health", "parent_id": "health", "confidence": 0.70}
            ],
            "miscellaneous": False,
        }
        with patch.dict(os.environ, {"TOPIC_CLASSIFIER_ENABLED": "true"}):
            with patch(
                "aiflow.core.managers.classification._analyzer.analyze_history",
                return_value=raw,
            ):
                payload, classification = classify_conversation(
                    "User: health, school, and money\n",
                )

        self.assertIsNotNone(classification)
        self.assertEqual(
            [t.id for t in classification.topics],
            ["health", "education_learning", "finance_money"],
        )
        self.assertEqual(payload["topic"], "Health")
        self.assertEqual(
            payload["topics"],
            ["Health", "Education & learning", "Finance & money"],
        )
        self.assertEqual(payload["topics"][0], payload["topic"])
        self.assertIn("categories", payload)
        self.assertEqual(
            payload["subtopics"],
            ["Mental health", "Education & learning", "Finance & money"],
        )

    def test_classify_conversation_explicit_miscellaneous_stores_residual(self):
        with patch.dict(os.environ, {"TOPIC_CLASSIFIER_ENABLED": "true"}):
            with patch(
                "aiflow.core.managers.classification._analyzer.analyze_history",
                return_value={"topics": [], "subtopics": [], "miscellaneous": True},
            ):
                payload, classification = classify_conversation("User: hello\n")

        self.assertTrue(classification.miscellaneous)
        self.assertEqual([t.id for t in classification.topics], ["miscellaneous"])
        self.assertEqual([s.id for s in classification.subtopics], ["miscellaneous__self"])
        self.assertEqual(classification.topics[0].confidence, 0.0)
        self.assertEqual(classification.subtopics[0].confidence, 0.0)
        self.assertEqual(payload["topic"], "Miscellaneous")
        self.assertEqual(payload["topics"], ["Miscellaneous"])
        self.assertEqual(payload["subtopics"], ["Miscellaneous"])


class AnalyzePromptRulesTest(SimpleTestCase):
    def test_new_rules_are_added_and_existing_rules_stay(self):
        self.assertIn("Use ids exactly as written above. Any other value is discarded.", prompt)
        self.assertIn(
            "Confidence reflects how clearly the conversation is about that category.",
            prompt,
        )
        self.assertIn(
            "Return every topic the conversation is actually about.",
            prompt,
        )
        self.assertIn("Mark exactly one as primary.", prompt)
        self.assertIn(
            "Classify the user's meaning, including earlier user turns. "
            "Do not tag a topic that only KAION introduced.",
            prompt,
        )
        self.assertIn(
            "Prefer a specific subtopic. If the topic fits and no specific subtopic does, "
            "use the subtopic whose id ends in __self.",
            prompt,
        )
        self.assertIn(
            "Tag every independently substantive theme. Do not tag an incidental mention.",
            prompt,
        )
        self.assertIn(
            "Use miscellaneous only when the content is substantive and no topic fits, "
            "including the broad topics. Set miscellaneous to false when the conversation "
            "has no substantive theme.",
            prompt,
        )
        self.assertIn(
            '{{"id": "exercise_fitness", "parent_id": "health", "confidence": 0.66}}',
            prompt,
        )
        self.assertIn(
            '{{"id": "work_life_balance", "parent_id": "work_goals_challenges", "confidence": 0.70}}',
            prompt,
        )
        self.assertIn("decided to protect two mornings for runs", prompt)
        self.assertNotIn("mental_health", prompt)
        self.assertNotIn("Never return both sides of an overlapping pair.", prompt)
        self.assertNotIn(
            "If the user names a subject and says nothing more about it, return no topic.",
            prompt,
        )
        self.assertNotIn(
            "Return at most the 2 topics the user spent most of the session on.",
            prompt,
        )
        self.assertNotIn(
            "When two topics could both fit, choose the one the conversation is about.",
            prompt,
        )
        self.assertNotIn("walking route", prompt)
        self.assertNotIn("My husband", prompt)
