from datetime import datetime
import importlib.util
import sys
import types
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch

from aiflow.taxonomy.topic_memory import (
    TOPIC_MEMORY_DAYS,
    TOPIC_PATTERN_LIMIT,
    aggregate_topic_patterns,
    format_topic_pattern_lines,
    is_topic_pattern_payload,
    render_recurring_themes,
)
from aiflow.text_limits import SESSION_SUMMARY_MAX_LENGTH, clip_stored_text
from aiflow.summary_format import compact_session_summary
from aiflow.workflow.prompts.base.summary_prompt import BASE_PROMPT
from aiflow.workflow.prompts.base.analyze_prompt import prompt as ANALYZE_PROMPT


def _load_embeddings_module():
    """Load embeddings.py without importing aiflow.utils (that package pulls Django)."""
    name = "aiflow.utils.embeddings"
    existing = sys.modules.get(name)
    if existing is not None and hasattr(existing, "get_embedding"):
        return existing

    utils_name = "aiflow.utils"
    utils_dir = Path(__file__).resolve().parents[1] / "utils"
    utils_pkg = sys.modules.get(utils_name)
    if utils_pkg is None or getattr(utils_pkg, "__file__", None):
        utils_pkg = types.ModuleType(utils_name)
        utils_pkg.__path__ = [str(utils_dir)]
        utils_pkg.__package__ = utils_name
        sys.modules[utils_name] = utils_pkg

    path = utils_dir / "embeddings.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


try:
    _embeddings = _load_embeddings_module()
    get_embedding = _embeddings.get_embedding
except Exception:
    get_embedding = None


class TopicPatternFormatTest(TestCase):
    def test_pattern_line_includes_feeling_and_outcome(self):
        lines = format_topic_pattern_lines(
            [
                {
                    "topic_id": "work_goals_challenges",
                    "label": "Work",
                    "count": 3,
                    "feeling": "negative",
                    "last_outcome": "decided to raise it with their manager",
                }
            ]
        )
        self.assertEqual(
            lines,
            [
                "Work — a few times, generally negative — last: decided to raise it with their manager"
            ],
        )

    def test_aggregate_counts_sessions_and_keeps_latest_outcome(self):
        rows = [
            {
                "topic_id": "health",
                "subtopic_id": "",
                "session_id": 1,
                "feeling": "positive",
                "outcome_note": "morning runs finally stuck",
                "created_at": datetime(2026, 1, 1),
            },
            {
                "topic_id": "health",
                "subtopic_id": "",
                "session_id": 2,
                "feeling": "negative",
                "outcome_note": "travel knocked it off",
                "created_at": datetime(2026, 2, 1),
            },
            {
                "topic_id": "health",
                "subtopic_id": "exercise",
                "session_id": 2,
                "feeling": "mixed",
                "outcome_note": "should not count as a second topic",
                "created_at": datetime(2026, 2, 1),
            },
        ]
        patterns = aggregate_topic_patterns(rows)
        self.assertEqual(len(patterns), 1)
        self.assertEqual(TOPIC_PATTERN_LIMIT, 7)
        self.assertEqual(TOPIC_MEMORY_DAYS, 90)
        self.assertEqual(patterns[0]["count"], 2)
        self.assertEqual(patterns[0]["last_outcome"], "travel knocked it off")
        self.assertIn(patterns[0]["feeling"], {"positive", "negative"})

    def test_prompt_line_is_ready_for_recurring_section(self):
        lines = format_topic_pattern_lines(
            [
                {
                    "topic_id": "health",
                    "label": "Health",
                    "count": 4,
                    "feeling": "positive",
                    "last_outcome": "morning runs finally stuck",
                }
            ]
        )
        text = "Recurring themes across recent sessions: " + "; ".join(lines) + "."
        self.assertIn("Health — several times, generally positive", text)
        self.assertIn("morning runs finally stuck", text)
        self.assertFalse(text.startswith("(no "))

    def test_empty_patterns_yield_no_lines(self):
        self.assertEqual(format_topic_pattern_lines([]), [])
        self.assertEqual(aggregate_topic_patterns([]), [])

    def test_pattern_payload_is_detected_and_rendered(self):
        patterns = [
            {
                "topic_id": "health",
                "label": "Health",
                "count": 2,
                "feeling": "positive",
                "last_outcome": "morning runs finally stuck",
            }
        ]
        self.assertTrue(is_topic_pattern_payload(patterns))
        self.assertFalse(is_topic_pattern_payload([{"topics": [{"id": "health"}]}]))
        self.assertEqual(
            render_recurring_themes(format_topic_pattern_lines(patterns)),
            "Recurring themes across recent sessions: "
            "Health — a few times, generally positive — last: morning runs finally stuck.",
        )

    def test_keeps_seven_patterns_from_a_longer_list(self):
        rows = [
            {
                "topic_id": f"topic_{i}",
                "subtopic_id": "",
                "session_id": i,
                "feeling": "neutral",
                "outcome_note": "",
                "created_at": datetime(2026, 1, i + 1),
            }
            for i in range(10)
        ]
        patterns = aggregate_topic_patterns(rows)
        self.assertEqual(len(patterns), 7)
        self.assertEqual(len(format_topic_pattern_lines(patterns)), 7)


class SessionSummaryLimitTest(TestCase):
    def test_cap_is_2000(self):
        self.assertEqual(SESSION_SUMMARY_MAX_LENGTH, 2000)

    def test_clip_passes_through_short_text(self):
        self.assertEqual(clip_stored_text("hello", 2000), "hello")
        self.assertIsNone(clip_stored_text(None, 2000))

    def test_clip_hard_cuts_at_the_cap(self):
        text = "a" * (SESSION_SUMMARY_MAX_LENGTH + 50)
        clipped = clip_stored_text(text, SESSION_SUMMARY_MAX_LENGTH)
        self.assertEqual(len(clipped), SESSION_SUMMARY_MAX_LENGTH)
        self.assertTrue(clipped.startswith("aaa"))


class CompactSummaryTest(TestCase):
    def test_compact_keeps_welcome_tags_and_short_text(self):
        raw = """
        <text>They talked about work stress. They felt worn down because travel knocked the morning runs off. They decided to raise it with their manager.</text>
        <outcome>B</outcome>
        <future_commitment>Raise it with their manager.</future_commitment>
        <lasting_topic></lasting_topic>
        <confidence>0.80</confidence>
        """
        compact = compact_session_summary(raw)
        self.assertIn("<outcome>B</outcome>", compact)
        self.assertIn("Raise it with their manager.", compact)
        self.assertLessEqual(len(compact), SESSION_SUMMARY_MAX_LENGTH)
        self.assertIn("work stress", compact)
        self.assertIn("felt worn down because travel knocked the morning runs off", compact)
        self.assertNotIn("They also mentioned a fourth thing.", compact)

    def test_compact_keeps_only_three_sentences_in_text(self):
        raw = (
            "<text>One. Two. Three. Four should be dropped.</text>"
            "<outcome>A</outcome>"
            "<future_commitment></future_commitment>"
            "<lasting_topic></lasting_topic>"
            "<confidence>0.10</confidence>"
        )
        compact = compact_session_summary(raw)
        self.assertIn("One. Two. Three.", compact)
        self.assertNotIn("Four should be dropped", compact)


class SummaryPromptTest(TestCase):
    def test_sentence_two_asks_for_feeling_and_cause(self):
        self.assertIn("Sentence 2 — FEELING + CAUSE only", BASE_PROMPT)
        self.assertIn("Must NOT contain a decision or plan", BASE_PROMPT)
        self.assertIn("Sentence 3 — CONCLUSION only", BASE_PROMPT)
        self.assertIn("Sentence 1 — TOPIC only", BASE_PROMPT)
        self.assertIn("Do not put the decision in sentence 1 or 2", BASE_PROMPT)
        self.assertNotIn("Sentence 2: how the user felt about it.", BASE_PROMPT)

    def test_prompt_includes_good_and_bad_examples(self):
        self.assertIn("Good example:", BASE_PROMPT)
        self.assertIn("Bad example (do not do this", BASE_PROMPT)
        self.assertIn("felt worn down because the load followed them into the evenings", BASE_PROMPT)
        self.assertIn("They decided to raise the workload with their manager this week.", BASE_PROMPT)


class AnalyzePromptTest(TestCase):
    def test_outcome_note_can_land_on_each_topic(self):
        self.assertIn("separate outcome_note on each of those topics", ANALYZE_PROMPT)
        self.assertIn("protect two mornings for runs", ANALYZE_PROMPT)
        self.assertIn("not a paraphrase of the", ANALYZE_PROMPT)


class EmbeddingRetryTest(TestCase):
    @skipUnless(get_embedding is not None, "embeddings module could not be loaded")
    @patch("aiflow.utils.embeddings._get_client")
    def test_get_embedding_retries_then_succeeds(self, get_client):
        client = MagicMock()
        fail = Exception("timeout")
        ok = MagicMock()
        ok.usage = None
        ok.data = [MagicMock(embedding=[0.1, 0.2])]
        client.embeddings.create.side_effect = [fail, ok]
        get_client.return_value = client

        with patch("aiflow.utils.embeddings.time.sleep"):
            vector = get_embedding("hello", retries=3)

        self.assertEqual(vector, [0.1, 0.2])
        self.assertEqual(client.embeddings.create.call_count, 2)

    @skipUnless(get_embedding is not None, "embeddings module could not be loaded")
    @patch("aiflow.utils.embeddings._get_client")
    def test_get_embedding_returns_none_after_retries(self, get_client):
        client = MagicMock()
        client.embeddings.create.side_effect = Exception("timeout")
        get_client.return_value = client

        with patch("aiflow.utils.embeddings.time.sleep"):
            vector = get_embedding("hello", retries=3)

        self.assertIsNone(vector)
        self.assertEqual(client.embeddings.create.call_count, 3)
