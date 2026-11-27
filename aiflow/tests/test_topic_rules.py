"""Golden cases for the structural rule engine.

These run without a model or a database: the point is that the invariants hold
whatever the model returns.
"""

from unittest import TestCase

from aiflow.taxonomy import get_taxonomy, validate
from aiflow.taxonomy.rules import SubtopicTag, TopicTag, apply_limits


class RuleEngineTest(TestCase):
    def setUp(self):
        get_taxonomy.cache_clear()
        self.taxonomy = get_taxonomy()

    def _ids(self, classification):
        return [t.id for t in classification.topics]

    def test_work_life_balance_and_lifestyle_are_both_kept(self):
        # work_life_balance is a subtopic; lifestyle_daily_living is a main topic.
        result = validate(
            {
                "topics": [
                    {"id": "lifestyle_daily_living", "confidence": 0.79},
                ],
                "subtopics": [
                    {"id": "work_life_balance", "confidence": 0.82},
                ],
            },
            self.taxonomy,
        )
        self.assertEqual(
            self._ids(result),
            ["work_goals_challenges", "lifestyle_daily_living"],
        )
        self.assertEqual(
            [t.id for t in result.topics if t.is_primary],
            ["work_goals_challenges"],
        )
        self.assertEqual(
            [s.id for s in result.subtopics],
            ["work_life_balance", "lifestyle_daily_living__self"],
        )
        self.assertFalse(result.miscellaneous)

    def test_higher_confidence_topic_is_primary_when_both_sides_are_kept(self):
        result = validate(
            {
                "topics": [
                    {"id": "lifestyle_daily_living", "confidence": 0.90},
                ],
                "subtopics": [
                    {"id": "work_life_balance", "confidence": 0.60},
                ],
            },
            self.taxonomy,
        )
        self.assertEqual(
            self._ids(result),
            ["lifestyle_daily_living", "work_goals_challenges"],
        )
        self.assertEqual(
            [t.id for t in result.topics if t.is_primary],
            ["lifestyle_daily_living"],
        )
        self.assertEqual(
            [s.id for s in result.subtopics],
            ["work_life_balance", "lifestyle_daily_living__self"],
        )
        self.assertFalse(result.miscellaneous)

    def test_job_learning_and_education_are_both_kept(self):
        # learning_training_job_development is a subtopic; education_learning is a main topic.
        result = validate(
            {
                "topics": [
                    {"id": "education_learning", "confidence": 0.70},
                ],
                "subtopics": [
                    {"id": "learning_training_job_development", "confidence": 0.88},
                ],
            },
            self.taxonomy,
        )
        self.assertEqual(
            self._ids(result),
            ["work_goals_challenges", "education_learning"],
        )
        self.assertEqual(
            [t.id for t in result.topics if t.is_primary],
            ["work_goals_challenges"],
        )
        self.assertEqual(
            [s.id for s in result.subtopics],
            ["learning_training_job_development", "education_learning__self"],
        )
        self.assertFalse(result.miscellaneous)

    def test_orphan_subtopic_gets_its_parent(self):
        result = validate(
            {"subtopics": [{"id": "parenting", "confidence": 0.70}]},
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["personal_relationships"])
        self.assertEqual([s.id for s in result.subtopics], ["parenting"])

    def test_subtopic_parent_comes_from_taxonomy_not_the_model(self):
        result = validate(
            {
                "topics": [{"id": "health", "confidence": 0.8, "primary": True}],
                "subtopics": [
                    {"id": "mental_health", "parent_id": "work_life_balance", "confidence": 0.7}
                ],
            },
            self.taxonomy,
        )
        self.assertEqual([s.parent_id for s in result.subtopics], ["health"])

    def test_over_tagging_keeps_every_topic(self):
        result = validate(
            {
                "topics": [
                    {"id": "health", "confidence": 0.90, "primary": True},
                    {"id": "personal_relationships", "confidence": 0.88},
                    {"id": "education_learning", "confidence": 0.86},
                    {"id": "meaning_fulfillment", "confidence": 0.85},
                    {"id": "leisure", "confidence": 0.84},
                    {"id": "finance_money", "confidence": 0.83},
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(
            self._ids(result),
            [
                "health",
                "personal_relationships",
                "education_learning",
                "meaning_fulfillment",
                "leisure",
                "finance_money",
            ],
        )
        self.assertEqual([t.id for t in result.topics if t.is_primary], ["health"])
        self.assertEqual(
            [s.id for s in result.subtopics],
            [
                "health__self",
                "personal_relationships__self",
                "education_learning__self",
                "meaning_fulfillment__self",
                "leisure__self",
                "finance_money__self",
            ],
        )

    def test_low_confidence_topics_are_kept(self):
        result = validate(
            {"topics": [{"id": "health", "confidence": 0.10, "primary": True}]},
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["health"])
        self.assertEqual(result.topics[0].confidence, 0.10)
        self.assertTrue(result.topics[0].is_primary)
        self.assertFalse(result.miscellaneous)

    def test_lower_confidence_second_topic_is_kept(self):
        result = validate(
            {
                "topics": [
                    {"id": "health", "confidence": 0.95, "primary": True},
                    {"id": "education_learning", "confidence": 0.58},
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["health", "education_learning"])
        self.assertTrue(result.topics[0].is_primary)
        self.assertFalse(result.topics[1].is_primary)

    def test_unknown_ids_are_no_tag(self):
        result = validate(
            {"topics": [{"id": "totally_made_up", "confidence": 0.99, "primary": True}]},
            self.taxonomy,
        )
        self.assertEqual(result.topics, ())
        self.assertEqual(result.subtopics, ())
        self.assertFalse(result.miscellaneous)
        self.assertEqual(result.groupings, ())

    def test_miscellaneous_never_co_occurs_with_a_topic(self):
        result = validate(
            {
                "topics": [{"id": "health", "confidence": 0.9, "primary": True}],
                "miscellaneous": True,
            },
            self.taxonomy,
        )
        self.assertFalse(result.miscellaneous)
        self.assertEqual(self._ids(result), ["health"])

    def test_empty_payload_is_no_tag(self):
        result = validate({}, self.taxonomy)
        self.assertFalse(result.miscellaneous)
        self.assertEqual(result.topics, ())
        self.assertEqual(result.subtopics, ())
        self.assertEqual(result.groupings, ())

    def test_missing_confidence_does_not_crash(self):
        result = validate(
            {"topics": [{"id": "health", "primary": True}]},
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["health"])
        self.assertEqual(result.topics[0].confidence, 0)
        self.assertTrue(result.topics[0].is_primary)
        self.assertFalse(result.miscellaneous)

    def test_groupings_are_derived_from_surviving_topics(self):
        result = validate(
            {
                "topics": [
                    {"id": "work_goals_challenges", "confidence": 0.9, "primary": True},
                    {"id": "personal_relationships", "confidence": 0.85},
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(result.groupings, ("professional", "personal"))

    def test_feeling_and_outcome_survive_allowlist_and_limits(self):
        result = validate(
            {
                "topics": [
                    {
                        "id": "health",
                        "confidence": 0.92,
                        "primary": True,
                        "feeling": "positive",
                        "outcome_note": "morning runs finally stuck",
                    },
                    {
                        "id": "finance_money",
                        "confidence": 0.20,
                        "feeling": "negative",
                        "outcome_note": "kept with the lower-confidence topic",
                    },
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["health", "finance_money"])
        self.assertEqual([t.id for t in result.topics if t.is_primary], ["health"])
        self.assertEqual(result.topics[0].feeling, "positive")
        self.assertEqual(result.topics[0].outcome_note, "morning runs finally stuck")
        self.assertEqual(result.topics[1].feeling, "negative")
        self.assertEqual(
            result.topics[1].outcome_note,
            "kept with the lower-confidence topic",
        )
        as_dict = result.as_dict()["topics"]
        self.assertEqual(as_dict[0]["feeling"], "positive")
        self.assertEqual(as_dict[0]["outcome_note"], "morning runs finally stuck")
        self.assertEqual(as_dict[1]["feeling"], "negative")
        self.assertEqual(as_dict[1]["outcome_note"], "kept with the lower-confidence topic")

    def test_unknown_feeling_is_dropped_unknown_outcome_is_stripped(self):
        result = validate(
            {
                "topics": [
                    {
                        "id": "health",
                        "confidence": 0.9,
                        "primary": True,
                        "feeling": "ecstatic",
                        "outcome_note": "  keep this   clause  ",
                    }
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(result.topics[0].feeling, "")
        self.assertEqual(result.topics[0].outcome_note, "keep this clause")

    def test_outcome_note_is_capped(self):
        result = validate(
            {
                "topics": [
                    {
                        "id": "health",
                        "confidence": 0.9,
                        "primary": True,
                        "feeling": "neutral",
                        "outcome_note": "x" * 600,
                    }
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(len(result.topics[0].outcome_note), 500)

    def test_low_confidence_parent_keeps_its_subtopic(self):
        result = validate(
            {
                "topics": [
                    {"id": "work_goals_challenges", "confidence": 0.95, "primary": True},
                    {"id": "personal_relationships", "confidence": 0.20},
                ],
                "subtopics": [
                    {"id": "parenting", "parent_id": "personal_relationships", "confidence": 0.20}
                ],
            },
            self.taxonomy,
        )
        self.assertEqual(
            self._ids(result),
            ["work_goals_challenges", "personal_relationships"],
        )
        self.assertEqual(
            [t.id for t in result.topics if t.is_primary],
            ["work_goals_challenges"],
        )
        self.assertEqual(
            [s.id for s in result.subtopics],
            ["parenting", "work_goals_challenges__self"],
        )

    def test_topic_without_a_specific_subtopic_receives_self(self):
        result = validate(
            {"topics": [{"id": "health", "confidence": 0.8, "primary": True}]},
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["health"])
        self.assertEqual([s.id for s in result.subtopics], ["health__self"])
        self.assertEqual(result.subtopics[0].parent_id, "health")
        self.assertEqual(result.subtopics[0].confidence, 0.8)
        self.assertFalse(result.miscellaneous)

    def test_explicit_false_miscellaneous_stays_empty(self):
        result = validate({"miscellaneous": False}, self.taxonomy)
        self.assertEqual(result.topics, ())
        self.assertEqual(result.subtopics, ())
        self.assertFalse(result.miscellaneous)
        self.assertEqual(result.groupings, ())

    def test_non_boolean_miscellaneous_is_no_tag(self):
        for payload in (
            {"miscellaneous": "true"},
            {"miscellaneous": "false"},
            {"miscellaneous": None},
            {"topics": []},
        ):
            result = validate(payload, self.taxonomy)
            self.assertFalse(result.miscellaneous, payload)
            self.assertEqual(result.topics, (), payload)
            self.assertEqual(result.subtopics, (), payload)
            self.assertEqual(result.groupings, (), payload)

    def test_explicit_true_miscellaneous_with_no_topics(self):
        result = validate({"miscellaneous": True}, self.taxonomy)
        self.assertTrue(result.miscellaneous)
        self.assertEqual([t.id for t in result.topics], ["miscellaneous"])
        self.assertEqual(result.topics[0].grouping, "miscellaneous")
        self.assertEqual(result.topics[0].confidence, 0.0)
        self.assertTrue(result.topics[0].is_primary)
        self.assertEqual([s.id for s in result.subtopics], ["miscellaneous__self"])
        self.assertEqual(result.subtopics[0].parent_id, "miscellaneous")
        self.assertEqual(result.subtopics[0].confidence, 0.0)
        self.assertEqual(result.groupings, ("miscellaneous",))

    def test_subtopic_is_dropped_when_its_parent_does_not_survive(self):
        kept, surviving = apply_limits(
            [
                TopicTag(
                    id="work_goals_challenges",
                    grouping="professional",
                    confidence=0.95,
                    is_primary=True,
                )
            ],
            [
                SubtopicTag(
                    id="parenting",
                    parent_id="personal_relationships",
                    confidence=0.80,
                )
            ],
        )
        self.assertEqual([t.id for t in kept], ["work_goals_challenges"])
        self.assertEqual([s.id for s in surviving], [])
        self.assertTrue(kept[0].is_primary)
