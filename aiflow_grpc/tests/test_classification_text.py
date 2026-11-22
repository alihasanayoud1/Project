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


class AnalyzePromptRulesTest(SimpleTestCase):
    def test_new_rules_are_added_and_existing_rules_stay(self):
        self.assertIn("Use ids exactly as written above. Any other value is discarded.", prompt)
        self.assertIn("Never return both sides of an overlapping pair.", prompt)
        self.assertIn(
            "Confidence reflects how clearly the conversation is about that category.",
            prompt,
        )
        self.assertIn(
            "Return at most the 2 topics the user spent most of the session on.",
            prompt,
        )
        self.assertIn(
            "If the user names a subject and says nothing more about it, return no topic.",
            prompt,
        )
        self.assertIn(
            "When two topics could both fit, choose the one the conversation is about.",
            prompt,
        )
        self.assertNotIn("walking route", prompt)
        self.assertNotIn("My husband", prompt)
