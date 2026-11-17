import logging

from pgvector.django import CosineDistance
from django.db.models import Count, Func, IntegerField
from django.db.models.functions import Trim

from aiflow.core.database import finish_user_assessment
from aiflow.models import Answer, Question, UserProfile
from aiflow.utils.embeddings import QUERY, get_embedding

logger = logging.getLogger(__name__)


def _previous_bank_pair_ids():
    """Ids of the previous Enneagram bank (two A/B rows per question) once the
    8-point bank (one row per question) is imported. Those questions and their
    answers stay in the database; they are just no longer asked. Before the new
    bank exists nothing is excluded, so the old questions keep being served."""
    rows = Question.objects.filter(test_type="ENNEAGRAM").annotate(
        row_count=Func("answers", function="jsonb_array_length", output_field=IntegerField())
    )
    if not rows.filter(row_count=1).exists():
        return Question.objects.none().values("question_id")
    return rows.exclude(row_count=1).values("question_id")


def get_answered_sub_ids(user_id: int, question) -> set:
    """Sub-statement ids already answered by this user for a given group."""
    return set(
        Answer.objects.filter(
            user_id=user_id,
            question=question,
            answerd=True,
            sub_question_id__isnull=False,
        ).values_list("sub_question_id", flat=True)
    )


def get_next_subquestion(user_id: int, question):
    """Return the next unanswered sub-statement dict for this group, or None.

    ENNEAGRAM groups are forced-choice and scored at the group level, so they
    have no per-statement progression here.
    """
    if question.test_type == "ENNEAGRAM":
        return None

    answered = get_answered_sub_ids(user_id, question)
    for sub in (question.answers or []):
        if sub.get("id") not in answered:
            return sub
    return None


def is_group_complete(user_id: int, question) -> bool:
    """True when the user has no more sub-statements to answer for this group."""
    if question.test_type == "ENNEAGRAM":
        return Answer.objects.filter(
            user_id=user_id,
            question=question,
            answerd=True,
        ).exists()

    sub_ids = {s.get("id") for s in (question.answers or [])}
    if not sub_ids:
        return True
    return sub_ids.issubset(get_answered_sub_ids(user_id, question))


def _complete_group_ids(user_id: int) -> list:
    """Group ids the user has fully finished (all sub-statements answered)."""
    touched = (
        Question.objects
        .filter(answer__user_id=user_id, answer__answerd=True)
        .distinct()
    )
    return [q.question_id for q in touched if is_group_complete(user_id, q)]


def _get_test_type_progress(user_id: int) -> dict:
    """Return answered question/group count for each test type."""
    rows = (
        Question.objects
        .filter(
            answer__user_id=user_id,
            answer__answerd=True,
        )
        .values("test_type")
        .annotate(
            answered_groups=Count(
                "question_id",
                distinct=True,
            )
        )
    )

    return {
        row["test_type"]: row["answered_groups"]
        for row in rows
        if row["test_type"]
    }


def _get_answered_sub_ids(user_id: int) -> set:
    """Return all answered sub-question ids for the user in one query."""
    return set(
        Answer.objects.filter(
            user_id=user_id,
            answerd=True,
            sub_question_id__isnull=False,
        ).values_list("sub_question_id", flat=True)
    )


def save_question(parsed: dict):
    """Save or update question in the database."""
    answers = parsed.get("subquestions", [])

    Question.objects.update_or_create(
        question_id=parsed["id"],
        defaults={
            "question_text": parsed["mainQuestion"],
            "answers": answers
        }
    )


def fetch_similar_question(
    user_id: int,
    input_text: str,
    dimension: str = None,
    facet: str = None,
):
    logger.info("=" * 80)
    logger.info("[fetch_similar_question] Started")
    logger.info(
        "Inputs | user_id=%s | dimension=%s | facet=%s",
        user_id,
        dimension,
        facet,
    )
    logger.info("Input Text: %s", input_text)

    try:
        data = f"""
        Dimension: {dimension}
        Facet: {facet}
        Main Question: {input_text}
        """.strip()

        logger.info("Embedding Input:\n%s", data)
        query_embedding = get_embedding(data, input_type=QUERY)
        if not query_embedding:
            logger.error("Embedding generation failed.")
            return {
                "status": "error",
                "message": "Embedding failed"
            }

        logger.info(
            "Embedding generated successfully. Length=%s",
            len(query_embedding),
        )

        logger.debug("Embedding: %s", query_embedding)
        query_embedding = [float(x) for x in query_embedding]

        answered_question_ids = _complete_group_ids(user_id)

        logger.info(
            "Fully-answered Groups Count: %s",
            len(answered_question_ids),
        )

        profile = UserProfile.objects.filter(user_id=user_id).first()

        profiling_complentess = (
            profile.profile_completeness
            if profile else 0
        )

        logger.info(
            "Profile Completeness: %s",
            profiling_complentess,
        )

        queryset = (
            Question.objects
            .exclude(question_id__in=answered_question_ids)
            .exclude(embedding__isnull=True)
            .exclude(question_id__in=_previous_bank_pair_ids())
        )

        total_candidates = queryset.count()

        logger.info(
            "Questions after removing answered/null embedding: %s",
            total_candidates,
        )

        # if profiling_complentess < 80:
        #     logger.info("Applying filter: Excluding ENNEAGRAM questions.")
        #     queryset = queryset.exclude(test_type="ENNEAGRAM")
        # else:
        #     logger.info("Applying filter: Only ENNEAGRAM questions.")
        #     queryset = queryset.filter(test_type="ENNEAGRAM")

        filtered_count = queryset.count()
        logger.info(
            "Questions after filter: %s",
            filtered_count,
        )

        logger.info("Searching nearest question using L2Distance...")

        ranked_questions = (
            queryset
            .annotate(
                distance=CosineDistance(
                    "embedding",
                    query_embedding,
                )
            )
            .order_by("distance")
        )

        logger.info("Top 5 Similar Questions:")

        for i, q in enumerate(ranked_questions[:5], start=1):
            logger.info(
                "[%s] id=%s | distance=%.6f | dimension=%s | facet=%s | text=%s",
                i,
                q.question_id,
                q.distance,
                q.dimension,
                q.facet,
                q.question_text,
            )

        test_type_progress = _get_test_type_progress(user_id)

        logger.info(
            "Test Type Progress | %s",
            test_type_progress,
        )

        test_types = list(
            queryset
            .values_list("test_type", flat=True)
            .distinct()
        )

        test_types = [
            test_type
            for test_type in test_types
            if test_type
        ]

        test_types.sort(
            key=lambda test_type: test_type_progress.get(
                test_type,
                0,
            )
        )

        logger.info(
            "Test Types ordered by progress | %s",
            [
                (
                    test_type,
                    test_type_progress.get(test_type, 0),
                )
                for test_type in test_types
            ],
        )

        ranked_candidates = list(ranked_questions[:50])

        answered_sub_ids = _get_answered_sub_ids(user_id)

        questions_by_type = {}

        for cand in ranked_candidates:
            questions_by_type.setdefault(
                cand.test_type,
                []
            ).append(cand)

        question = None
        next_sub = None

        for test_type in test_types:
            for cand in questions_by_type.get(test_type, []):
                if cand.test_type == "ENNEAGRAM":
                    question = cand
                    break

                for sub in cand.answers or []:
                    if sub.get("id") not in answered_sub_ids:
                        question = cand
                        next_sub = sub
                        break

                if question:
                    break

            if question:
                break

        if not question:
            logger.warning("No servable question found.")
            return {
                "status": "finished",
                "message": "No more questions",
            }

        logger.info("Question Selected")
        logger.info("Question ID      : %s", question.question_id)
        logger.info("Question Type    : %s", question.test_type)
        logger.info("Dimension        : %s", question.dimension)
        logger.info("Facet            : %s", question.facet)

        if question.test_type == "ENNEAGRAM":
            # Forced-choice: keep the whole question + its options (group level).
            logger.info("Formatting ENNEAGRAM options.")
            main_question = question.question_text
            options = question.answers or []
            if len(options) == 1:
                # 8-point forced choice: one row whose options carry the labels.
                options = [{"question": o["label"]} for o in options[0].get("answers") or []]

            if options:
                main_question += "\n\nOptions:\n"
                for i, option in enumerate(options, 1):
                    main_question += f"{i}. {option['question']}\n"

            logger.info(
                "Returning ENNEAGRAM Question ID=%s",
                question.question_id,
            )
            logger.info("=" * 80)

            return {
                "status": "success",
                "id": question.question_id,
                "sub_question_id": None,
                "mainQuestion": main_question,
            }

        # HEXACO / MBTI: serve the next unanswered sub-statement on its own.
        logger.info(
            "Returning Question ID=%s | sub_question_id=%s",
            question.question_id,
            next_sub.get("id"),
        )
        logger.info(
            "Sub-statement: %s",
            next_sub.get("question"),
        )
        logger.info("=" * 80)

        return {
            "status": "success",
            "id": question.question_id,
            "sub_question_id": next_sub.get("id"),
            "mainQuestion": next_sub.get("question"),
        }

    except Exception:
        logger.exception(
            "[fetch_similar_question] Unexpected error"
        )

        return {
            "status": "error",
            "message": "Internal Server Error",
        }


def get_question_by_id(question_id: int):
    try:
        return Question.objects.get(question_id=question_id)
    except Question.DoesNotExist:
        return None


def get_unanswered_questions_by_facet(
    user,
    dimension,
    facet,
    session=None
):
    # Trimmed, case-insensitive match: some rows carry stray whitespace
    # (e.g. "Judging/Preceiving ") and would be missed by an exact filter.
    questions = (
        Question.objects
        .annotate(
            dimension_trim=Trim("dimension"),
            facet_trim=Trim("facet"),
        )
        .filter(
            dimension_trim__iexact=(dimension or "").strip(),
            facet_trim__iexact=(facet or "").strip(),
        )
    )

    unanswered_sub_questions = []

    for question in questions:
        answered_sub_ids = get_answered_sub_ids(
            user.id,
            question
        )

        for sub_question in question.answers or []:
            sub_question_id = sub_question.get("id")

            if not sub_question_id:
                continue

            if str(sub_question_id) in {
                str(answered_id)
                for answered_id in answered_sub_ids
            }:
                continue

            unanswered_sub_questions.append(
                {
                    "main_question_id": question.question_id,
                    "sub_question_id": sub_question_id,
                    "question": sub_question.get("question"),
                    "main_question": question,
                    "dimension": question.dimension,
                    "facet": question.facet,
                    "test_type": question.test_type,
                }
            )

    return unanswered_sub_questions