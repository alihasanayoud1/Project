import logging
import os
from collections import deque

from aiflow.workflow.agents.base.scoring_conv.scoring import evaluate_questions_batch
from aiflow.workflow.agents.base.scoring_conv.extract_facets import (
    analyze_conversation_coverage,
    resolve_facet,
)
from aiflow.core.database import get_unanswered_questions_by_facet
from aiflow.core.managers.evalute import AnswerManager

logger = logging.getLogger(__name__)

# Upper bound on how many sub-questions one batch run will even attempt to
# score. It can still come back with fewer answered -- the scoring agent
# leaves answerText empty (and save_score skips the row) for anything it
# finds no real evidence for -- this just caps how many are offered to it.
MAX_BATCH_QUESTIONS = int(os.getenv("MAX_BATCH_QUESTIONS", "8"))

# Slots taken by MBTI first, when the conversation has evaluable MBTI axes.
# Without a reservation the HEXACO facets (listed first, 4-8 sub-statements
# each) filled the whole budget and MBTI was never scored. Unused reserved
# slots fall through to HEXACO.
MBTI_RESERVED_SLOTS = int(os.getenv("MBTI_RESERVED_SLOTS", "3"))


def _select_sub_questions(facet_queues):
    """Pick up to MAX_BATCH_QUESTIONS sub-questions from per-facet queues.

    MBTI queues are served first up to MBTI_RESERVED_SLOTS, then every queue
    is served round-robin (one sub-question per facet per round) so a single
    facet can no longer consume the entire budget.
    """
    selected = []

    def round_robin(queues, limit):
        active = [queue for queue in queues if queue["items"]]
        while active and len(selected) < limit:
            for queue in list(active):
                if len(selected) >= limit:
                    break
                selected.append(queue["items"].popleft())
                if not queue["items"]:
                    active.remove(queue)

    mbti_queues = [q for q in facet_queues if q["test_type"] == "MBTI"]
    round_robin(mbti_queues, min(MBTI_RESERVED_SLOTS, MAX_BATCH_QUESTIONS))
    round_robin(facet_queues, MAX_BATCH_QUESTIONS)

    return selected


def analyze_and_score_conversation(user, conversation: str, session=None, history_id=None):
    logger.info("========== START CONVERSATION ANALYSIS ==========")
    logger.info("User: %s", user.id if user else None)
    logger.info("Conversation length: %s characters", len(conversation))

    logger.info("STEP 1: Starting facet coverage analysis")

    coverage_result = analyze_conversation_coverage(conversation)

    logger.info(
        "STEP 1 DONE: Found %s facets",
        len(coverage_result.covered_facets),
    )

    logger.info("STEP 2: Fetching unanswered sub questions")

    facet_queues = []
    seen_facets = set()

    evaluable = sorted(
        (
            facet_item
            for facet_item in coverage_result.covered_facets
            if facet_item.status == "can_evaluate"
        ),
        key=lambda facet_item: facet_item.confidence,
        reverse=True,
    )

    for facet_item in coverage_result.covered_facets:
        if facet_item.status != "can_evaluate":
            logger.info(
                "Skipping facet %s because status=%s",
                facet_item.facet,
                facet_item.status,
            )

    for facet_item in evaluable:
        resolved = resolve_facet(facet_item.dimension, facet_item.facet)

        if not resolved:
            logger.warning(
                "Unresolvable facet from coverage agent | dimension=%r | facet=%r",
                facet_item.dimension,
                facet_item.facet,
            )
            continue

        facet_key = (resolved["dimension"], resolved["facet"])
        if facet_key in seen_facets:
            continue
        seen_facets.add(facet_key)

        sub_questions = get_unanswered_questions_by_facet(
            user=user,
            dimension=resolved["dimension"],
            facet=resolved["facet"],
            session=session,
        )

        items = deque(
            item
            for item in sub_questions
            if item.get("test_type") != "ENNEAGRAM" and item.get("sub_question_id")
        )

        logger.info(
            "Facet %s/%s (%s, confidence=%s): %s unanswered sub questions",
            resolved["dimension"],
            resolved["facet"],
            resolved["testType"],
            facet_item.confidence,
            len(items),
        )

        facet_queues.append(
            {
                "test_type": resolved["testType"],
                "items": items,
            }
        )

    selected = _select_sub_questions(facet_queues)

    questions_grouped = {}

    for item in selected:
        main_question = item["main_question"]
        main_question_id = str(item["main_question_id"])

        if main_question_id not in questions_grouped:
            questions_grouped[main_question_id] = {
                "mainQuestionId": main_question_id,
                "question": main_question.question_text,
                "dimension": main_question.dimension,
                "facet": main_question.facet,
                "subQuestions": [],
                "_main_question_object": main_question,
            }

        questions_grouped[main_question_id]["subQuestions"].append(
            {
                "questionId": str(item["sub_question_id"]),
                "question": item.get("question"),
            }
        )

        logger.info(
            "Added Sub Question | test_type=%s | main_question_id=%s | sub_question_id=%s",
            item.get("test_type"),
            main_question_id,
            item["sub_question_id"],
        )

    logger.info(
        "Selected %s/%s sub questions (MBTI=%s, reserved MBTI slots=%s)",
        len(selected),
        MAX_BATCH_QUESTIONS,
        sum(1 for item in selected if item.get("test_type") == "MBTI"),
        MBTI_RESERVED_SLOTS,
    )

    questions_to_evaluate = []
    questions_by_id = {}

    for main_question_id, grouped_question in questions_grouped.items():
        main_question = grouped_question.pop("_main_question_object")

        questions_by_id[main_question_id] = main_question
        questions_to_evaluate.append(grouped_question)

    logger.info(
        "STEP 2 DONE: Total Main Questions=%s",
        len(questions_to_evaluate),
    )

    if not questions_to_evaluate:
        logger.warning("No unanswered questions found")

        return {
            "coverage": coverage_result,
            "questions": [],
            "scores": [],
        }

    logger.info("STEP 3: Starting batch scoring")

    scoring_result = evaluate_questions_batch(
        conversation=conversation,
        questions=questions_to_evaluate,
        current_time_context=getattr(session, "client_time_context", None),
        user_timezone=getattr(
            getattr(user, "profile", None),
            "timezone",
            "UTC",
        ),
    )

    logger.info(
        "Main questions scored: %s",
        len(scoring_result.results),
    )

    for main_result in scoring_result.results:
        main_question_id = str(main_result.mainQuestionId)

        logger.info(
            "Processing Main Question ID=%s",
            main_question_id,
        )

        main_question = questions_by_id.get(main_question_id)

        if not main_question:
            logger.warning(
                "No Question object found for Main Question ID=%s",
                main_question_id,
            )
            continue

        for answer in main_result.answers:
            sub_question_id = str(answer.questionId)
            answer_value = answer.answerValue
            answer_text = answer.answerText

            logger.info(
                "Saving result | main_question_id=%s | sub_question_id=%s | value=%s | answer=%s",
                main_question.question_id,
                sub_question_id,
                answer_value,
                answer_text,
            )

            AnswerManager.save_score(
                user=user,
                session=session,
                question=main_question,
                sub_question_id=sub_question_id,
                answer_value=answer_value,
                answer_text=answer_text,
            )

    logger.info("STEP 4 DONE: Batch scoring completed")
    logger.info("========== END CONVERSATION ANALYSIS ==========")

    return {
        "coverage": coverage_result,
        "questions": questions_to_evaluate,
        "scores": scoring_result,
    }
