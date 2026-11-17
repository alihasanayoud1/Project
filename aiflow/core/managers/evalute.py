import threading
import logging
from django.db import connection as db_connection
from django.utils.timezone import now
from asgiref.sync import async_to_sync
from django.contrib.auth.models import User
from aiflow.models import Question, Answer, UserSession
from aiflow.core.external import evaluate_api, answer_api
from aiflow.core.database import (
    create_log,
    get_user_profile_missing_trait_focus_data,
    get_question_by_id,
    fetch_similar_question,
)
from aiflow.core.database.question import get_next_subquestion, get_answered_sub_ids

from aiflow.workflow.agents.base.scoring import Scoring, get_best_option

logger = logging.getLogger(__name__)


def extract_category_and_trait(keys: list[str]) -> str:
    result = []

    for key in keys:
        parts = key.split(":")
        if len(parts) == 3 and parts[0] in ("HEXACO", "MBTI"):
            result.append(f"{parts[1]}:{parts[2]}")

    return ", ".join(result)


class AnswerManager:
    scoring_engine = Scoring()

    @staticmethod
    def save_score(
        user,
        session,
        question,
        sub_question_id,
        answer_value,
        answer_text=None,
    ):
        try:
            sub_question_id = int(sub_question_id)
        except (TypeError, ValueError):
            logger.warning(
                "Invalid sub_question_id=%s",
                sub_question_id,
            )
            return None

        valid_sub_ids = {
            int(sub_question.get("id"))
            for sub_question in (question.answers or [])
            if sub_question.get("id") is not None
        }

        if sub_question_id not in valid_sub_ids:
            logger.warning(
                "Sub question %s does not belong to question %s",
                sub_question_id,
                question.question_id,
            )
            return None

        already_answered = get_answered_sub_ids(
            user.id,
            question,
        )

        already_answered = {
            str(answered_id)
            for answered_id in already_answered
        }

        if str(sub_question_id) in already_answered:
            logger.info(
                "Sub question %s already answered for question %s",
                sub_question_id,
                question.question_id,
            )
            return None

        text = (answer_text or "").strip()

        if not text:
            logger.info(
                "No conversational evidence for sub_question %s (question %s); "
                "leaving it for direct asking",
                sub_question_id,
                question.question_id,
            )
            return None

        text = text[:2000]

        answer = Answer.objects.create(
            user=user,
            session=session,
            question=question,
            sub_question_id=sub_question_id,
            scores={
                "answers": [
                    {
                        "questionId": str(sub_question_id),
                        "answerValue": answer_value,
                    }
                ],
                "type": "session",
            },
            answer_text=text,
            user_answer_text=text,
            answerd=True,
            score=True,
            answer_type="session",
        )

        logger.info(
            "Created Answer | main_question_id=%s | sub_question_id=%s | value=%s | answer=%s",
            question.question_id,
            sub_question_id,
            answer_value,
            text,
        )

        session_key = session.session_key if session else None

        scores_json = {
            "answers": [
                {
                    "questionId": str(sub_question_id),
                    "answerValue": answer_value,
                    "answerText": text,
                }
            ],
            "type": "session",
        }

        answer_api(
            user.id,
            session_key,
            question.question_id,
            scores_json,
        )

        index = get_best_option(scores_json)

        evaluate_api(
            user.id,
            question.question_id,
            index,
            session_key,
            "answered",
        )

        logger.info(
            "Sub-question submitted | question_id=%s | sub_question_id=%s",
            question.question_id,
            sub_question_id,
        )

        return answer

    @staticmethod
    def fetch_next_question(user_id: int, text: str = "Question") -> dict:
        try:
            response = async_to_sync(
                get_user_profile_missing_trait_focus_data
            )(user_id)

            missing_trait_focus = response.get(
                "missing_trait_focus",
                ""
            ) or []

            dimension = facet = None

            if missing_trait_focus:
                dimension = extract_category_and_trait(
                    missing_trait_focus
                )

            return fetch_similar_question(
                user_id=user_id,
                input_text=text,
                dimension=dimension,
                facet=facet,
            )

        except Exception as e:
            logger.error(
                f"[fetch_next_question] error: {e}"
            )

            create_log(
                input_data="fetch_next_question error",
                output_data={"error": str(e)},
                name="fetch_next_question error",
            )

            return {
                "status": "error",
                "flow_status": "error",
                "message": str(e),
                "mainQuestion": "",
            }

    @staticmethod
    def submit_answer(
        user_id: int,
        session_id: str,
        question_id: int,
        answer_text: str,
        topic: str,
    ) -> dict:
        try:
            return AnswerManager._store_answer(
                user_id=user_id,
                question_id=question_id,
                answer_text=answer_text,
                session_id=session_id,
                topic=topic,
            )

        except Exception as e:
            logger.warning(
                f"submit_answer error: {e}"
            )

            create_log(
                session_id,
                "submit_answer error",
                {"error": str(e)},
            )

            return {
                "status": "error",
                "flow_status": "error",
                "message": str(e),
            }

    @staticmethod
    def _background_process(
        answer_id: int,
        user_id: int,
        session_id: str,
        question_id: int,
        answer_text: str,
    ):
        try:
            question = get_question_by_id(question_id)

            if not question:
                Answer.objects.filter(id=answer_id, score=False).update(answerd=False)
                return

            answer = Answer.objects.filter(
                id=answer_id
            ).first()

            if not answer:
                return

            if answer_text == "skip":
                Answer.objects.filter(
                    id=answer_id
                ).update(
                    answerd=True,
                    scores={},
                    score=True,
                )

                if question.test_type != "ENNEAGRAM":
                    sub_id = answer.sub_question_id

                    if sub_id:
                        scores_json = {
                            "answers": [
                                {
                                    "questionId": str(sub_id),
                                    "answerValue": 0,
                                }
                            ],
                            "type": "question",
                        }

                        answer_api(
                            user_id,
                            session_id,
                            question.question_id,
                            scores_json,
                        )

                        index = get_best_option(
                            scores_json
                        )

                        evaluate_api(
                            user_id,
                            question.question_id,
                            index,
                            session_id,
                            "skip",
                        )

                return

            if question.test_type == "ENNEAGRAM" and len(question.answers or []) == 1:
                # 8-point forced choice: one row per question whose options are
                # valued 1-8 (A strongest -> B strongest). Score ONE value.
                sub = question.answers[0]
                value = AnswerManager.scoring_engine.score_choice(
                    question=question.question_text, answer=answer_text, options=sub.get("answers") or [],
                )
                if value is None:
                    Answer.objects.filter(id=answer_id).update(answerd=False, score=False)
                    return

                scores_json = {
                    "answers": [{"questionId": str(sub["id"]), "answerValue": value, "answerText": answer_text}],
                    "type": "question",
                }
                Answer.objects.filter(id=answer_id).update(scores=scores_json, answerd=True, score=True)
                answer_api(user_id, session_id, question_id, scores_json)
                evaluate_api(user_id, question_id, str(value), session_id, answer_text)
                logger.info(f"ENNEAGRAM 8-point scoring completed for answer_id={answer_id} value={value}")
                return

            if question.test_type == "ENNEAGRAM":
                final_options = ""
                options = question.answers or []

                if options:
                    final_options += "\n\nOptions:\n"

                    for i, option in enumerate(
                        options,
                        1,
                    ):
                        final_options += (
                            f"questionId:{option['id']}. "
                            f"{option['question']}\n"
                        )

                scores_list, index = (
                    AnswerManager.scoring_engine.scoring_answer(
                        question=question.question_text,
                        answer=answer_text,
                        list_answers=final_options,
                    )
                )

                if not index:
                    Answer.objects.filter(
                        id=answer_id
                    ).update(
                        answerd=False,
                        score=False,
                    )

                    return

                scores_json = {
                    "answers": scores_list,
                    "type": "question",
                }

                answer_api(
                    user_id,
                    session_id,
                    question_id,
                    scores_json,
                )

                Answer.objects.filter(
                    id=answer_id
                ).update(
                    scores=scores_json,
                    answerd=True,
                    score=True,
                )

                evaluate_api(
                    user_id,
                    question_id,
                    index,
                    session_id,
                    answer_text,
                )

                logger.info(
                    f"ENNEAGRAM scoring completed for answer_id={answer_id}"
                )

                return

            sub_id = answer.sub_question_id

            sub = next(
                (
                    s
                    for s in (question.answers or [])
                    if s.get("id") == sub_id
                ),
                None,
            )

            if sub is None:
                logger.warning(
                    f"Sub-statement {sub_id} not found in group {question_id}"
                )

                Answer.objects.filter(
                    id=answer_id
                ).update(
                    answerd=False,
                    score=False,
                )

                return

            value = AnswerManager.scoring_engine.score_statement(
                statement=sub.get("question", ""),
                answer=answer_text,
            )

            if value is None:
                Answer.objects.filter(
                    id=answer_id
                ).update(
                    answerd=False,
                    score=False,
                )

                return

            scores_json = {
                "answers": [
                    {
                        "questionId": str(sub_id),
                        "answerValue": value,
                        "answerText": answer_text,
                    }
                ],
                "type": "question",
            }

            Answer.objects.filter(
                id=answer_id
            ).update(
                scores=scores_json,
                answerd=True,
                score=True,
            )

            answer_api(
                user_id,
                session_id,
                question.question_id,
                scores_json,
            )

            index = get_best_option(
                scores_json
            )

            evaluate_api(
                user_id,
                question.question_id,
                index,
                session_id,
                answer_text,
            )

            logger.info(
                "Sub-question submitted | answer_id=%s | question_id=%s | sub_question_id=%s | value=%s",
                answer_id,
                question.question_id,
                sub_id,
                value,
            )

        except Exception as e:
            # Release the temporary reservation only if no score was stored.
            # A later delivery failure must not erase a valid local score.
            Answer.objects.filter(id=answer_id, score=False).update(answerd=False)
            logger.exception(
                f"Background processing failed: {e}"
            )

        finally:
            db_connection.close()

    @staticmethod
    def _group_scoring_done(user_id, question) -> bool:
        sub_ids = {
            s.get("id")
            for s in (question.answers or [])
        }

        if not sub_ids:
            return False

        done = set(
            Answer.objects.filter(
                user_id=user_id,
                question=question,
                answerd=True,
                score=True,
                sub_question_id__isnull=False,
            ).values_list(
                "sub_question_id",
                flat=True,
            )
        )

        return sub_ids.issubset(done)

    @staticmethod
    def _finalize_group_if_complete(
        user_id,
        session_id,
        question,
        answer_text,
        score_type="question",
    ):
        if not AnswerManager._group_scoring_done(
            user_id,
            question,
        ):
            return

        rows = Answer.objects.filter(
            user_id=user_id,
            question=question,
            answerd=True,
            sub_question_id__isnull=False,
        )

        score_map = {}

        for row in rows:
            for entry in (row.scores or {}).get(
                "answers",
                [],
            ):
                score_map[
                    str(entry.get("questionId"))
                ] = entry.get("answerValue")

        answers = []

        for sub in (question.answers or []):
            sid = str(sub.get("id"))

            if sid in score_map:
                answers.append(
                    {
                        "questionId": sid,
                        "answerValue": score_map[sid],
                    }
                )

        if not answers:
            return

        scores_json = {
            "answers": answers,
            "type": score_type,
        }

        answer_api(
            user_id,
            session_id,
            question.question_id,
            scores_json,
        )

        index = get_best_option(
            {"answers": answers}
        )

        evaluate_api(
            user_id,
            question.question_id,
            index,
            session_id,
            "answered",
        )

        logger.info(
            f"Group {question.question_id} complete; reported {len(answers)} "
            f"sub-statement scores to backend."
        )

    @staticmethod
    def _store_answer(
        user_id: int,
        question_id: int,
        answer_text: str,
        session_id: str,
        topic: str,
    ) -> dict:
        answer = None
        try:
            question = Question.objects.get(
                question_id=question_id
            )

            user = User.objects.get(
                id=user_id
            )

            session = UserSession.objects.get(
                session_key=session_id
            )

            next_sub = get_next_subquestion(
                user_id,
                question,
            )

            sub_question_id = (
                next_sub.get("id")
                if next_sub
                else None
            )

            answer = Answer.objects.create(
                question=question,
                session=session,
                user=user,
                sub_question_id=sub_question_id,
                user_answer_text=answer_text,
                answer_text=answer_text,
                # Reserve while background scoring runs, so selecting the next
                # topic cannot immediately serve this same item again. Failed
                # or unscorable attempts release this reservation below.
                answerd=True,
                scores={},
                created_at=now(),
            )

            threading.Thread(
                target=AnswerManager._background_process,
                args=(
                    answer.id,
                    user_id,
                    session_id,
                    question_id,
                    answer_text,
                ),
                daemon=True,
            ).start()

            response = AnswerManager.fetch_next_question(
                user_id=user_id,
                text=topic,
            )

            response["answer_id"] = answer.id

            return response

        except Exception as e:
            if answer is not None:
                Answer.objects.filter(id=answer.id, score=False).update(answerd=False)
            logger.warning(
                f"[_store_answer] error: {e}"
            )

            create_log(
                session_id,
                "_store_answer error",
                {"error": str(e)},
            )

            return {
                "status": "error",
                "flow_status": "error",
                "message": str(e),
            }