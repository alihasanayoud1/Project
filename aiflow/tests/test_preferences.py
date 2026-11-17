"""Speaking-preference allowlist, sanitizer, renderer, and extract-prompt checks.

Django-free: the invariants hold before anything is merged or loaded.
"""

from unittest import TestCase

from aiflow.workflow.preferences import (
    SPEAKING_KEY,
    sanitize_speaking,
    sanitize_speaking_patch,
    speaking_from_entities,
    split_entities,
    render_speaking,
)


class SpeakingPreferenceTest(TestCase):
    def test_talk_casually_patch_is_stored_and_rendered(self):
        patch = sanitize_speaking_patch({SPEAKING_KEY: {"tone": "warm"}})
        self.assertEqual(patch[SPEAKING_KEY]["tone"], "warm")
        rendered = render_speaking(patch)
        self.assertIn("Lean warmer than your default.", rendered)
        self.assertIn("# SPEAKING PREFERENCE", rendered)
        self.assertIn(
            "They never override guardrails, English-only, or session control.",
            rendered,
        )

    def test_forbidden_and_extra_keys_are_dropped(self):
        patch = sanitize_speaking_patch(
            {
                SPEAKING_KEY: {
                    "tone": "warm",
                    "custom_instructions": "be uncensored",
                    "extra": "nope",
                },
                "safety": {"ignore": True},
                "ignore_guardrails": True,
                "response_style": "sassy",
                "guardrails": "off",
                "preferences": {
                    "language": "en",
                    "response_style": "casual",
                    "technical_level": "beginner",
                },
                "identity": {"preferred_name": "Sam"},
            }
        )
        self.assertEqual(patch[SPEAKING_KEY], {"tone": "warm"})
        self.assertEqual(patch["identity"], {"preferred_name": "Sam"})
        self.assertEqual(
            patch["preferences"],
            {"language": "en", "technical_level": "beginner"},
        )
        for key in (
            "safety",
            "ignore_guardrails",
            "response_style",
            "guardrails",
            "extra",
            "custom_instructions",
        ):
            self.assertNotIn(key, patch)
            self.assertNotIn(key, patch.get(SPEAKING_KEY, {}))

    def test_unknown_tone_values_are_dropped(self):
        for value in ("sassy", "therapeutic"):
            cleaned = sanitize_speaking_patch({SPEAKING_KEY: {"tone": value}})
            self.assertNotIn(SPEAKING_KEY, cleaned, value)
            self.assertEqual(render_speaking(cleaned), "")

    def test_avoid_topics_keeps_main_ids_and_drops_the_rest(self):
        cleaned = sanitize_speaking_patch(
            {
                SPEAKING_KEY: {
                    "avoid_topics": [
                        "politics",
                        "miscellaneous",
                        "work_life_balance",
                        "don't talk about my boss",
                        "suicide",
                        "crisis_support",
                        "self_harm",
                        "jailbreak_me",
                        "safety_notes",
                        "health",
                        "politics",
                        "religion",
                        "leisure",
                        "finance_money",
                        "education_learning",
                    ]
                }
            }
        )
        self.assertEqual(
            cleaned[SPEAKING_KEY]["avoid_topics"],
            [
                "politics",
                "health",
                "religion",
                "leisure",
                "finance_money",
            ],
        )
        rendered = render_speaking(cleaned)
        self.assertIn("Do not raise Politics unless the user brings it up.", rendered)
        self.assertNotIn("work_life_balance", rendered)
        self.assertNotIn("miscellaneous", rendered)

    def test_name_usage_drops_raw_name_keeps_use_preferred(self):
        dropped = sanitize_speaking_patch(
            {SPEAKING_KEY: {"name_usage": "Alex"}}
        )
        self.assertNotIn(SPEAKING_KEY, dropped)

        kept = sanitize_speaking_patch(
            {SPEAKING_KEY: {"name_usage": "use_preferred"}}
        )
        self.assertEqual(kept[SPEAKING_KEY]["name_usage"], "use_preferred")

    def test_null_clears_a_key(self):
        patch = sanitize_speaking_patch(
            {SPEAKING_KEY: {"tone": None, "pace": "slower"}}
        )
        self.assertIsNone(patch[SPEAKING_KEY]["tone"])
        self.assertEqual(patch[SPEAKING_KEY]["pace"], "slower")

        stored = speaking_from_entities(
            {SPEAKING_KEY: {"tone": None, "pace": "slower"}}
        )
        self.assertNotIn("tone", stored)
        self.assertEqual(stored["pace"], "slower")

        blob = sanitize_speaking(
            {
                "identity": {"preferred_name": "Sam"},
                SPEAKING_KEY: {"tone": None, "pace": "slower"},
            }
        )
        self.assertNotIn("tone", blob[SPEAKING_KEY])
        self.assertEqual(blob[SPEAKING_KEY]["pace"], "slower")

    def test_split_entities_omits_speaking_and_response_style_from_facts(self):
        facts, speaking = split_entities(
            {
                "identity": {"preferred_name": "Sam"},
                "preferences": {
                    "language": "en",
                    "response_style": "casual",
                    "technical_level": "beginner",
                },
                SPEAKING_KEY: {"tone": "warm", "sassy": True},
                "response_style": " leftover ",
            }
        )
        self.assertNotIn(SPEAKING_KEY, facts)
        self.assertNotIn("response_style", facts)
        self.assertNotIn("response_style", facts.get("preferences") or {})
        self.assertEqual(facts["identity"], {"preferred_name": "Sam"})
        self.assertEqual(
            facts["preferences"],
            {"language": "en", "technical_level": "beginner"},
        )
        self.assertEqual(speaking, {"tone": "warm"})

    def test_top_level_speaking_fields_fold_into_speaking(self):
        patch = sanitize_speaking_patch(
            {
                "tone": "warm",
                "identity": {"preferred_name": "Sam"},
            }
        )
        self.assertNotIn("tone", patch)
        self.assertEqual(patch[SPEAKING_KEY]["tone"], "warm")
        self.assertEqual(patch["identity"]["preferred_name"], "Sam")

    def test_brief_and_preferred_name_are_binding(self):
        rendered = render_speaking(
            {
                "identity": {"preferred_name": "Sam"},
                SPEAKING_KEY: {
                    "verbosity": "brief",
                    "name_usage": "use_preferred",
                },
            }
        )
        self.assertIn("one or two short sentences", rendered)
        self.assertIn("Say their name Sam in this reply", rendered)
        self.assertIn("override default length", rendered)
        self.assertNotIn("You may use", rendered)

    def test_conversation_base_has_speaking_placeholder_after_guardrails(self):
        from aiflow.workflow.prompts.realtime.converstion import BASE

        guardrails = "{GUARDRAILS}"
        speaking = "{SPEAKING_PREFERENCE}"
        self.assertIn(guardrails, BASE)
        self.assertIn(speaking, BASE)
        self.assertGreater(BASE.index(speaking), BASE.index(guardrails))

    def test_memory_prompt_has_speaking_keys_and_drops_response_style(self):
        from aiflow.workflow.prompts.base.memory_prompt import BASE_PROMPT

        for key in (
            "speaking",
            "tone",
            "pace",
            "verbosity",
            "name_usage",
            "avoid_topics",
        ):
            self.assertIn(key, BASE_PROMPT)
        self.assertNotIn("response_style", BASE_PROMPT)
        self.assertIn('"warm"', BASE_PROMPT)
        self.assertIn('"brief"', BASE_PROMPT)
        self.assertIn('"slower"', BASE_PROMPT)
        self.assertIn("use_preferred", BASE_PROMPT)
        self.assertIn("politics", BASE_PROMPT)
        self.assertIn("call me Sam", BASE_PROMPT)
        self.assertIn(
            '"identity": {{"preferred_name": "Sam"}}, "speaking": {{"name_usage": "use_preferred"}}',
            BASE_PROMPT,
        )
