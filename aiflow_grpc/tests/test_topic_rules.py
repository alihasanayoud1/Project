"""Golden cases for the structural rule engine.

These run without a model or a database: the point is that the invariants hold
whatever the model returns.
"""

from unittest import TestCase

from aiflow.taxonomy import get_taxonomy, validate


class RuleEngineTest(TestCase):
    def setUp(self):
        get_taxonomy.cache_clear()
        self.taxonomy = get_taxonomy()

    def _ids(self, classification):
        return [t.id for t in classification.topics]

    def test_collision_pair_reduces_to_the_model_s_higher_choice(self):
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
        self.assertEqual(self._ids(result), ["work_goals_challenges"])
        self.assertEqual([s.id for s in result.subtopics], ["work_life_balance"])

    def test_collision_survivor_follows_confidence_when_no_primary(self):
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
        self.assertEqual(self._ids(result), ["lifestyle_daily_living"])
        self.assertEqual(result.subtopics, ())

    def test_learning_vs_education_collision_keeps_the_higher_side(self):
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
        self.assertEqual(self._ids(result), ["work_goals_challenges"])
        self.assertEqual(
            [s.id for s in result.subtopics],
            ["learning_training_job_development"],
        )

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

    def test_over_tagging_is_capped(self):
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
        self.assertLessEqual(len(result.topics), self.taxonomy.limits.max_topics)
        self.assertEqual(sum(1 for t in result.topics if t.is_primary), 1)

    def test_low_confidence_topics_are_dropped(self):
        result = validate(
            {"topics": [{"id": "health", "confidence": 0.10, "primary": True}]},
            self.taxonomy,
        )
        self.assertEqual(result.topics, ())
        self.assertTrue(result.miscellaneous)

    def test_second_topic_outside_the_margin_is_dropped(self):
        result = validate(
            {
                "topics": [
                    {"id": "health", "confidence": 0.95, "primary": True},
                    {"id": "education_learning", "confidence": 0.58},
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["health"])

    def test_unknown_ids_are_discarded(self):
        result = validate(
            {"topics": [{"id": "totally_made_up", "confidence": 0.99, "primary": True}]},
            self.taxonomy,
        )
        self.assertEqual(result.topics, ())
        self.assertTrue(result.miscellaneous)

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

    def test_empty_payload_is_miscellaneous_alone(self):
        result = validate({}, self.taxonomy)
        self.assertTrue(result.miscellaneous)
        self.assertEqual(result.topics, ())
        self.assertEqual(result.subtopics, ())
        self.assertEqual(result.groupings, ("miscellaneous",))

    def test_missing_confidence_does_not_crash(self):
        result = validate(
            {"topics": [{"id": "health", "primary": True}]},
            self.taxonomy,
        )
        self.assertTrue(result.miscellaneous)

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
                        "outcome_note": "should be dropped with the topic",
                    },
                ]
            },
            self.taxonomy,
        )
        self.assertEqual(self._ids(result), ["health"])
        self.assertEqual(result.topics[0].feeling, "positive")
        self.assertEqual(result.topics[0].outcome_note, "morning runs finally stuck")
        as_dict = result.as_dict()["topics"][0]
        self.assertEqual(as_dict["feeling"], "positive")
        self.assertEqual(as_dict["outcome_note"], "morning runs finally stuck")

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

    def test_subtopic_is_dropped_when_its_parent_does_not_survive(self):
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
        self.assertEqual(self._ids(result), ["work_goals_challenges"])
        self.assertEqual(result.subtopics, ())
