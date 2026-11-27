"""Structural checks on the category taxonomy file itself."""

import json

from django.test import SimpleTestCase

from aiflow.taxonomy.loader import CATEGORIES_PATH, TaxonomyError, _build, get_taxonomy
from aiflow.taxonomy.render import render_taxonomy


def _raw():
    return json.loads(CATEGORIES_PATH.read_text(encoding="utf-8"))


class TaxonomyFileTest(SimpleTestCase):
    def setUp(self):
        get_taxonomy.cache_clear()
        self.taxonomy = get_taxonomy()

    def test_every_subtopic_has_an_existing_parent(self):
        topic_ids = {t.id for t in self.taxonomy.topics}
        for subtopic in self.taxonomy.subtopics:
            self.assertIn(
                subtopic.parent_id,
                topic_ids,
                f"subtopic {subtopic.id} points at a parent that does not exist",
            )

    def test_every_topic_has_a_known_grouping(self):
        for topic in self.taxonomy.topics:
            self.assertIn(topic.grouping, self.taxonomy.groupings)

    def test_declared_counts_match_the_file(self):
        expected = _raw()["expected_counts"]
        self.assertEqual(len(self.taxonomy.topics), expected["topics"])
        self.assertEqual(len(self.taxonomy.subtopics), expected["subtopics"])

    def test_collision_pairs_are_not_loaded(self):
        raw = _raw()
        self.assertNotIn("collisions", raw)
        self.assertFalse(hasattr(self.taxonomy, "collisions"))
        self.assertFalse(hasattr(self.taxonomy, "miscellaneous_definition"))
        for topic in raw["topics"]:
            self.assertNotIn("hint", topic)
        self.assertFalse(hasattr(self.taxonomy.topics[0], "hint"))

    def test_miscellaneous_is_a_main_topic(self):
        topic = self.taxonomy.topic(self.taxonomy.miscellaneous_id)
        self.assertIsNotNone(topic)
        self.assertEqual(topic.grouping, "miscellaneous")

    def test_self_duplicate_subtopics_use_suffix_pattern(self):
        topic_ids = {t.id for t in self.taxonomy.topics}
        self_dupes = [s for s in self.taxonomy.subtopics if s.id.endswith("__self")]
        self.assertEqual(len(self_dupes), len(self.taxonomy.topics))
        for subtopic in self_dupes:
            parent = self.taxonomy.topic(subtopic.parent_id)
            self.assertIsNotNone(parent)
            self.assertEqual(subtopic.id, f"{parent.id}__self")
            self.assertEqual(subtopic.label, parent.label)
            self.assertIn(subtopic.parent_id, topic_ids)

    def test_september_2026_list_is_the_loaded_taxonomy(self):
        """Every main topic has the diagram's dashed self box, plus real children."""
        raw = _raw()
        self.assertEqual(self.taxonomy.version, "1.3.0")
        self.assertEqual(raw["version"], "1.3.0")
        self.assertNotIn("limits", raw)
        self.assertNotIn("collisions", raw)
        self.assertFalse(hasattr(self.taxonomy, "limits"))
        self.assertEqual(len(self.taxonomy.topics), 24)
        self.assertEqual(len(self.taxonomy.subtopics), 67)
        self.assertEqual(self.taxonomy.topic("philosophy_ethics").grouping, "abstract")
        self.assertEqual(self.taxonomy.topic("about_kaion").grouping, "miscellaneous")
        self.assertEqual(
            self.taxonomy.subtopic("pets").parent_id,
            "lifestyle_daily_living",
        )
        self.assertEqual(
            [s.id for s in self.taxonomy.subtopics_of("brain_neuroplasticity")],
            [
                "general",
                "games_activities",
                "neuroplasticity_scores",
                "exploration",
                "brain_neuroplasticity__self",
            ],
        )
        self.assertEqual(
            [s.id for s in self.taxonomy.subtopics_of("health")],
            [
                "physical_health",
                "mental_health",
                "nutrition_food",
                "sleep_rest",
                "exercise_fitness",
                "health__self",
            ],
        )
        self.assertEqual(
            [s.id for s in self.taxonomy.subtopics_of("life_events_transitions")],
            [
                "moving_relocation",
                "bereavement_grief",
                "life_events_transitions__self",
            ],
        )
        self.assertEqual(
            [s.id for s in self.taxonomy.subtopics_of("lifestyle_daily_living")],
            [
                "pets",
                "daily_chores",
                "living_situation_housing_transportation",
                "renovations_home_improvement_repairs",
                "organization_decluttering",
                "daily_routines_habits",
                "lifestyle_daily_living__self",
            ],
        )
        self.assertEqual(
            [s.id for s in self.taxonomy.subtopics_of("technology_ai")],
            ["social_media_online_life", "technology_ai__self"],
        )
        self.assertEqual(
            [s.id for s in self.taxonomy.subtopics_of("society_culture")],
            ["gender_roles_and_stereotypes", "society_culture__self"],
        )
        self.assertFalse(hasattr(self.taxonomy, "collisions"))
        self.assertFalse(hasattr(self.taxonomy, "miscellaneous_definition"))

        expected_parents = {
            "clients_customers": "professional_relationships",
            "sleep_rest": "health",
            "exercise_fitness": "health",
            "exploration": "brain_neuroplasticity",
            "moving_relocation": "life_events_transitions",
            "bereavement_grief": "life_events_transitions",
            "renovations_home_improvement_repairs": "lifestyle_daily_living",
            "organization_decluttering": "lifestyle_daily_living",
            "daily_routines_habits": "lifestyle_daily_living",
            "social_media_online_life": "technology_ai",
        }
        self.assertEqual(len(expected_parents), 10)
        for subtopic_id, parent_id in expected_parents.items():
            subtopic = self.taxonomy.subtopic(subtopic_id)
            self.assertIsNotNone(subtopic, subtopic_id)
            self.assertEqual(subtopic.parent_id, parent_id, subtopic_id)

        for subtopic in self.taxonomy.subtopics:
            self.assertIsInstance(subtopic.guidance, str, subtopic.id)
            self.assertTrue(subtopic.guidance.strip(), subtopic.id)

        children = {}
        for subtopic in self.taxonomy.subtopics:
            children.setdefault(subtopic.parent_id, []).append(subtopic.id)
        for topic in self.taxonomy.topics:
            ids = children[topic.id]
            self.assertEqual(ids[-1], f"{topic.id}__self")

    def test_rendered_block_includes_guidance_without_a_second_rule_list(self):
        text = render_taxonomy(self.taxonomy)
        self.assertIn(
            "LIMITS: return every main topic that fits and every subtopic that fits.",
            text,
        )
        self.assertNotIn("OVERLAPPING PAIRS", text)
        self.assertNotIn("CLASSIFICATION PRINCIPLES:", text)
        sleep_lines = [line for line in text.splitlines() if "sleep_rest" in line]
        self.assertTrue(any("Distinguish:" in line for line in sleep_lines), sleep_lines)


class TaxonomyValidationTest(SimpleTestCase):
    """A malformed file must fail loudly rather than degrade classification."""

    def test_unknown_parent_is_rejected(self):
        raw = _raw()
        raw["subtopics"][0]["parent_id"] = "no_such_topic"
        with self.assertRaises(TaxonomyError):
            _build(raw)

    def test_duplicate_topic_id_is_rejected(self):
        raw = _raw()
        raw["topics"].append(dict(raw["topics"][0]))
        raw["expected_counts"]["topics"] += 1
        with self.assertRaises(TaxonomyError):
            _build(raw)

    def test_count_mismatch_is_rejected(self):
        raw = _raw()
        raw["expected_counts"]["topics"] += 1
        with self.assertRaises(TaxonomyError):
            _build(raw)

    def test_unknown_grouping_is_rejected(self):
        raw = _raw()
        raw["topics"][0]["grouping"] = "invented"
        with self.assertRaises(TaxonomyError):
            _build(raw)

    def test_missing_field_is_rejected(self):
        raw = _raw()
        del raw["version"]
        with self.assertRaises(TaxonomyError):
            _build(raw)
