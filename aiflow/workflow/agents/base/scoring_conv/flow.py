import logging
import os
from collections import deque

from aiflow.workflow.agents.base.scoring_conv.scoring import (
    BatchScoringResult,
    MainQuestionResult,
    evaluate_questions_batch,
)
from aiflow.workflow.agents.base.scoring_conv.extract_facets import (
    analyze_conversation_coverage,
    resolve_facet,
)
from aiflow.core.database import get_unanswered_questions_by_facet
from aiflow.core.managers.evalute import AnswerManager

logger = logging.getLogger(__name__)

# Upper bound on sub-questions per model request, not per conversation.
# All eligible sub-questions are offered in successive batches. It can still come back with fewer answered -- the scoring agent
# leaves answerText empty (and save_score skips the row) for anything it
# finds no real evidence for -- this just caps how many are offered to it.
MAX_BATCH_QUESTIONS = int(os.getenv("MAX_BATCH_QUESTIONS", "10"))

# Facet statuses whose sub-questions are offered to the scorer. Facets the
# coverage agent rated "need_more_evidence" are included (after the
# "can_evaluate" ones): users who answered a statement outright were being
# skipped because the coverage pass under-rated the facet. The scorer's
# evidence verification rejects anything the conversation does not support.
SCORABLE_STATUSES = ("can_evaluate", "need_more_evidence")

# Slots taken by MBTI first, when the conversation has evaluable MBTI axes.
# Without a reservation the HEXACO facets (listed first, 4-8 sub-statements
# each) filled the whole budget and MBTI was never scored. Unused reserved
# slots fall through to HEXACO.
MBTI_RESERVED_SLOTS = int(os.getenv("MBTI_RESERVED_SLOTS", "3"))

# Second look at sub-questions the main batch left empty although the
# coverage agent was confident their facet is in the conversation: a large
# batch misses answers a small one finds. Same verbatim-quote and verifier
# checks apply, so this only recovers answers, it does not loosen them.
RECALL_MIN_CONFIDENCE = float(os.getenv("RECALL_MIN_CONFIDENCE", "0.7"))
RECALL_BATCH_SIZE = int(os.getenv("RECALL_BATCH_SIZE", "5"))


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
    # Strong-coverage facets fill the budget first; weaker ones get the rest.
    strong_queues = [q for q in facet_queues if q["status"] == "can_evaluate"]
    round_robin(strong_queues, MAX_BATCH_QUESTIONS)
    round_robin(facet_queues, MAX_BATCH_QUESTIONS)

    return selected


def _chunk_questions(questions, size):
    """Split grouped main questions into batches of at most `size` sub-questions."""
    batches = []
    current = {}
    count = 0

    for question in questions:
        for sub_question in question["subQuestions"]:
            if count == size:
                batches.append(list(current.values()))
                current = {}
                count = 0

            group = current.setdefault(
                question["mainQuestionId"],
                {**question, "subQuestions": []},
            )
            group["subQuestions"].append(sub_question)
            count += 1

    if current:
        batches.append(list(current.values()))

    return batches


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
    # (main_question_id, sub_question_id) of facets eligible for the recall pass.
    recall_eligible = set()

    evaluable = sorted(
        (
            facet_item
            for facet_item in coverage_result.covered_facets
            if facet_item.status in SCORABLE_STATUSES
        ),
        key=lambda facet_item: (
            SCORABLE_STATUSES.index(facet_item.status),
            -facet_item.confidence,
        ),
    )

    for facet_item in coverage_result.covered_facets:
        if facet_item.status not in SCORABLE_STATUSES:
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

        if (
            facet_item.status == "can_evaluate"
            and facet_item.confidence >= RECALL_MIN_CONFIDENCE
        ):
            recall_eligible.update(
                (str(item["main_question_id"]), str(item["sub_question_id"]))
                for item in items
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
                "status": facet_item.status,
                "items": items,
            }
        )

    if MAX_BATCH_QUESTIONS < 1 or RECALL_BATCH_SIZE < 1:
        raise ValueError("Scoring batch sizes must be positive")

    # Drain the queues instead of silently abandoning everything after the
    # first batch. Each subsequent model request still obeys the same cap.
    selected = []
    seen_sub_questions = set()
    while any(queue["items"] for queue in facet_queues):
        for item in _select_sub_questions(facet_queues):
            key = (str(item["main_question_id"]), str(item["sub_question_id"]))
            if key not in seen_sub_questions:
                selected.append(item)
                seen_sub_questions.add(key)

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
        "Selected %s sub questions (batch size=%s, MBTI=%s, reserved MBTI slots=%s)",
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

    current_time_context = getattr(session, "client_time_context", None)
    user_timezone = getattr(
        getattr(user, "profile", None),
        "timezone",
        "UTC",
    )

    scoring_result = BatchScoringResult(results=[])
    failed_batches = []
    batches = _chunk_questions(questions_to_evaluate, MAX_BATCH_QUESTIONS)
    for batch_index, batch in enumerate(batches, 1):
        try:
            batch_result = evaluate_questions_batch(
                conversation=conversation,
                questions=batch,
                current_time_context=current_time_context,
                user_timezone=user_timezone,
            )
        except Exception:
            failed_batches.append([
                (question["mainQuestionId"], sub["questionId"])
                for question in batch for sub in question["subQuestions"]
            ])
            logger.exception("Scoring batch %s/%s failed; items remain unanswered",
                             batch_index, len(batches))
            continue
        scoring_result.results.extend(batch_result.results)

    if len(failed_batches) == len(batches):
        raise RuntimeError("All conversation scoring batches failed")

    logger.info(
        "Main questions scored: %s",
        len(scoring_result.results),
    )

    answers = {
        (str(main_result.mainQuestionId), str(answer.questionId)): answer
        for main_result in scoring_result.results
        for answer in main_result.answers
    }

    main_answers = {
        str(main_result.mainQuestionId): main_result.mainQuestionAnswer
        for main_result in scoring_result.results
    }

    # Sub questions the batch left empty or dropped from its output.
    recall_keys = {
        (question["mainQuestionId"], sub_question["questionId"])
        for question in questions_to_evaluate
        for sub_question in question["subQuestions"]
    } & recall_eligible
    recall_keys = {
        key
        for key in recall_keys
        if key not in answers or not answers[key].answerText
    }

    if recall_keys:
        logger.info(
            "STEP 3b: Recall pass for %s empty sub questions (batches of %s)",
            len(recall_keys),
            RECALL_BATCH_SIZE,
        )

        recall_questions = [
            {
                **question,
                "subQuestions": [
                    sub_question
                    for sub_question in question["subQuestions"]
                    if (question["mainQuestionId"], sub_question["questionId"]) in recall_keys
                ],
            }
            for question in questions_to_evaluate
        ]
        recall_questions = [
            question for question in recall_questions if question["subQuestions"]
        ]

        recovered = 0
        for batch in _chunk_questions(recall_questions, RECALL_BATCH_SIZE):
            try:
                recall_result = evaluate_questions_batch(
                    conversation=conversation,
                    questions=batch,
                    current_time_context=current_time_context,
                    user_timezone=user_timezone,
                )
            except Exception:
                # The main batch is already scored; a failed recall batch
                # only means those sub questions stay unanswered.
                logger.warning("Recall batch failed; keeping main batch result")
                continue

            for main_result in recall_result.results:
                for answer in main_result.answers:
                    key = (str(main_result.mainQuestionId), str(answer.questionId))
                    if key in recall_keys and answer.answerText:
                        answers[key] = answer
                        if not main_answers.get(key[0]):
                            main_answers[key[0]] = main_result.mainQuestionAnswer
                        recovered += 1

        logger.info("STEP 3b DONE: Recovered %s answers", recovered)

    # Return the same merged answers used below for persistence, including
    # recovered sub-questions and groups omitted from the original batch.
    scoring_result = BatchScoringResult(
        results=[
            MainQuestionResult(
                mainQuestionId=question["mainQuestionId"],
                mainQuestionAnswer=main_answers.get(question["mainQuestionId"], ""),
                answers=[
                    answers[(question["mainQuestionId"], sub["questionId"])]
                    for sub in question["subQuestions"]
                    if (question["mainQuestionId"], sub["questionId"]) in answers
                ],
            )
            for question in questions_to_evaluate
        ]
    )

    for (main_question_id, sub_question_id), answer in answers.items():
        main_question = questions_by_id.get(main_question_id)

        if not main_question:
            logger.warning(
                "No Question object found for Main Question ID=%s",
                main_question_id,
            )
            continue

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
        "failed_batches": failed_batches,
    }
