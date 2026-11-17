"""Enneagram 8-point forced choice (ADO-6243): one value 1-8 per question.

The LLM and the outbound HTTP calls are mocked; the database is real.
"""

from unittest import TestCase as PlainTestCase
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase

from aiflow.core.database.question import _previous_bank_pair_ids
from aiflow.core.managers.evalute import AnswerManager
from aiflow.models import Answer, Question
from aiflow.workflow.agents.base.scoring import Scoring

OPTIONS = [
    {"label": f"{strength}: {side}", "value": value}
    for value, (strength, side) in enumerate(
        [(s, "I plan ahead") for s in ("Strongly agree", "Agree", "Somewhat agree", "Neutral, leaning to")]
        + [(s, "I go with the flow") for s in ("Neutral, leaning to", "Somewhat agree", "Agree", "Strongly agree")],
        start=1,
    )
]


def _reply(text):
    response = MagicMock()
    response.choices = [MagicMock(message=MagicMock(content=text))]
    return response


@patch("aiflow.workflow.agents.base.scoring.save_response_token_usage")
class ScoreChoiceTests(PlainTestCase):
    def _score(self, reply):
        scoring = Scoring.__new__(Scoring)
        scoring.model = "m"
        scoring.client = MagicMock()
        scoring.client.chat.completions.create.return_value = _reply(reply)
        return scoring.score_choice("How do you work?", "answer", OPTIONS)

    def test_returns_the_chosen_option_value(self, _):
        self.assertEqual(self._score("<score>6</score>"), 6)

    def test_none_out_of_range_or_missing_tag_is_not_scored(self, _):
        for reply in ("<score>none</score>", "<score>9</score>", "<score>0</score>", "no tag"):
            self.assertIsNone(self._score(reply), reply)


@patch("aiflow.core.managers.evalute.db_connection")
@patch("aiflow.core.managers.evalute.evaluate_api")
@patch("aiflow.core.managers.evalute.answer_api")
class EnneagramForcedChoiceFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="enn-user", password="x")
        self.question = Question.objects.create(
            question_text="How do you usually work?",
            test_type="ENNEAGRAM",
            answers=[{"id": 905, "question": "How do you usually work?", "answers": OPTIONS}],
        )
        self.answer = Answer.objects.create(
            user=self.user, question=self.question, answer_text="I mostly plan, a bit loosely"
        )

    def _run(self):
        AnswerManager._background_process(
            answer_id=self.answer.id,
            user_id=self.user.id,
            session_id="s1",
            question_id=self.question.question_id,
            answer_text=self.answer.answer_text,
        )
        self.answer.refresh_from_db()

    def test_scores_one_value_and_sends_it_to_profiling_and_backend(self, answer_api, evaluate_api, _):
        with patch.object(AnswerManager.scoring_engine, "score_choice", return_value=3):
            self._run()
        expected = {
            "answers": [{"questionId": "905", "answerValue": 3, "answerText": self.answer.answer_text}],
            "type": "question",
        }
        answer_api.assert_called_once_with(self.user.id, "s1", self.question.question_id, expected)
        evaluate_api.assert_called_once_with(
            self.user.id, self.question.question_id, "3", "s1", self.answer.answer_text
        )
        self.assertTrue(self.answer.answerd and self.answer.score)
        self.assertEqual(self.answer.scores, expected)

    def test_no_preference_is_not_saved_or_sent(self, answer_api, evaluate_api, _):
        with patch.object(AnswerManager.scoring_engine, "score_choice", return_value=None):
            self._run()
        answer_api.assert_not_called()
        evaluate_api.assert_not_called()
        self.assertFalse(self.answer.answerd or self.answer.score)

    def test_skip_marks_answered_without_scoring_or_sending(self, answer_api, evaluate_api, _):
        self.answer.answer_text = "skip"
        self.answer.save()
        with patch.object(AnswerManager.scoring_engine, "score_choice") as choice:
            self._run()
        choice.assert_not_called()
        answer_api.assert_not_called()
        evaluate_api.assert_not_called()
        self.assertTrue(self.answer.answerd and self.answer.score)
        self.assertEqual(self.answer.scores, {})

    def test_old_two_row_pair_question_keeps_the_old_path(self, answer_api, evaluate_api, _):
        self.question.answers = [{"id": 1, "question": "A"}, {"id": 2, "question": "B"}]
        self.question.save()
        with patch.object(AnswerManager.scoring_engine, "score_choice") as choice, \
                patch.object(AnswerManager.scoring_engine, "scoring_answer", return_value=([], None)) as pair:
            self._run()
        choice.assert_not_called()
        pair.assert_called_once()


class PreviousBankSelectionTests(TestCase):
    """Old two-row Enneagram questions keep being asked until the 8-point bank
    is imported; after that they stay (with their answers) but are not asked."""

    def _question(self, rows):
        return Question.objects.create(question_text="q", test_type="ENNEAGRAM", answers=rows)

    def test_nothing_excluded_before_the_new_bank_exists(self):
        self._question([{"id": 1}, {"id": 2}])
        self.assertEqual(list(_previous_bank_pair_ids()), [])

    def test_pair_questions_excluded_once_the_new_bank_exists(self):
        old = self._question([{"id": 1}, {"id": 2}])
        new = self._question([{"id": 3, "answers": OPTIONS}])
        hexaco = Question.objects.create(question_text="h", test_type="HEXACO", answers=[{"id": 4}, {"id": 5}])
        ids = {row["question_id"] for row in _previous_bank_pair_ids()}
        self.assertEqual(ids, {old.question_id})
        self.assertNotIn(new.question_id, ids)
        self.assertNotIn(hexaco.question_id, ids)
        self.assertTrue(Question.objects.filter(question_id=old.question_id).exists())
