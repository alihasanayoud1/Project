"""Structural checks on the category taxonomy file itself."""

import json

from django.test import SimpleTestCase

from aiflow.taxonomy.loader import CATEGORIES_PATH, TaxonomyError, _build, get_taxonomy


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

    def test_collisions_reference_known_ids(self):
        known = {t.id for t in self.taxonomy.topics} | {s.id for s in self.taxonomy.subtopics}
        for collision in self.taxonomy.collisions:
            self.assertIn(collision.a, known)
            self.assertIn(collision.b, known)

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
        self.assertEqual(self.taxonomy.version, "1.2.0")
        self.assertEqual(len(self.taxonomy.topics), 24)
        self.assertEqual(len(self.taxonomy.subtopics), 57)
        self.assertEqual(self.taxonomy.limits.min_confidence, 0.55)
        self.assertEqual(self.taxonomy.limits.max_topics, 2)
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
                "brain_neuroplasticity__self",
            ],
        )
        self.assertEqual(
            [s.id for s in self.taxonomy.subtopics_of("society_culture")],
            ["gender_roles_and_stereotypes", "society_culture__self"],
        )
        self.assertEqual(len(self.taxonomy.collisions), 4)

        children = {}
        for subtopic in self.taxonomy.subtopics:
            children.setdefault(subtopic.parent_id, []).append(subtopic.id)
        for topic in self.taxonomy.topics:
            ids = children[topic.id]
            self.assertEqual(ids[-1], f"{topic.id}__self")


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
        del raw["limits"]
        with self.assertRaises(TaxonomyError):
            _build(raw)
