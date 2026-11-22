import os
import json
import logging
import re
from typing import Annotated, List
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone
from pydantic import BaseModel, Field
from agents import Agent, Runner
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.agents.base.scoring_conv.extract_facets import is_content_filter_error
from aiflow.workflow.agents.llm_clients import OPENAI_ASYNC_CLIENT
from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel

logger = logging.getLogger(__name__)

MODEL_NAME = os.getenv("MODEL")

MODEL = OpenAIChatCompletionsModel(
    model=MODEL_NAME,
    openai_client=OPENAI_ASYNC_CLIENT,
)


class AnswerScore(BaseModel):
    questionId: str
    answerValue: Annotated[int, Field(ge=1, le=5)]
    answerText: str


class MainQuestionResult(BaseModel):
    mainQuestionId: str
    mainQuestionAnswer: str
    answers: List[AnswerScore]


class BatchScoringResult(BaseModel):
    results: List[MainQuestionResult]


_USER_MESSAGE_RE = re.compile(
    r"(?m)^User:\s*(.*?)(?=^(?:Assistant|User):|\Z)",
    re.DOTALL,
)


def _user_messages(conversation: str) -> List[str]:
    return [
        message.strip()
        for message in _USER_MESSAGE_RE.findall(conversation)
        if message.strip()
    ]


def _normalize_quote(text: str) -> str:
    return " ".join(text.split()).casefold()


def _validate_answer_evidence(
    result: BatchScoringResult,
    user_messages: List[str],
) -> BatchScoringResult:
    user_text = _normalize_quote(" ".join(user_messages))

    for main_result in result.results:
        for answer in main_result.answers:
            quote = _normalize_quote(answer.answerText)
            if quote and quote in user_text:
                continue

            if answer.answerText or answer.answerValue != 3:
                logger.warning(
                    "Ignoring unsupported scoring result | main_question_id=%s | sub_question_id=%s",
                    main_result.mainQuestionId,
                    answer.questionId,
                )
            answer.answerText = ""
            answer.answerValue = 3

    return result


def _current_time_context(timezone_name: str = "UTC") -> dict:
    try:
        user_timezone = ZoneInfo(timezone_name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        user_timezone = ZoneInfo("UTC")

    now = timezone.now().astimezone(user_timezone)
    return {
        "local_datetime": now.isoformat(timespec="seconds"),
        "utc_datetime": now.astimezone(ZoneInfo("UTC")).isoformat(timespec="seconds"),
        "timezone": user_timezone.key,
    }


batch_scoring_agent = Agent(
    name="Batch Personality Scoring Agent",
    model=MODEL,
    output_type=BatchScoringResult,
    instructions="""
You are an expert conversation analyst and personality assessment evaluator.

Your task is to evaluate every personality sub-question using ONLY statements made by the USER.

The input contains:

1. The user's messages from the conversation. Assistant messages are excluded.
2. The current local date and time (`local_datetime`), matching UTC instant
   (`utc_datetime`), and the user's IANA timezone.
3. A list of main personality questions.
4. Each main question contains multiple sub-questions.

Use the provided current date and timezone to interpret relative time
expressions such as "today", "yesterday", "tomorrow", or "last week".
Respect any explicit date or time stated by the user. The reference time is
context only, not evidence about the user's personality; never use it to
invent or complete an answer that the user did not provide.

Each sub-question contains:
- questionId
- question

IMPORTANT:
Each sub-question must be evaluated independently.

STEP 1 — FIND USER EVIDENCE

For EVERY sub-question, search all provided user messages.

Find the USER statement or statements that best answer that specific sub-question.

The assistant's messages MUST NEVER be used as evidence.

The user may have answered indirectly or naturally without being explicitly asked the exact question.

If the answer is found in one user message:
Copy the relevant sentence or phrase VERBATIM.

If the answer is spread across multiple user messages:
Combine only the relevant user statements, still using their exact words.

answerText is a QUOTE, not a summary, explanation, description, or
third-person analysis of the user's behavior. Never write your own sentence
about what the user's words imply — copy the user's own words themselves.


Do NOT invent information.

Do NOT use information that was said only by the assistant.

Topical relevance is NOT the same as an answer. If the conversation touches a
closely related topic or facet — even a very strong match (>80% related) —
but the user never actually said something that answers THIS specific
sub-question, that is NOT evidence. Treat it exactly like no evidence found.

A short, standalone fragment (a bare number, time, date, or one-word reply)
is NEVER enough context by itself, even if it superficially overlaps with the
sub-question's wording or topic. Example: the user saying "Eleven in the
morning" is NOT evidence for "I usually prepare things in advance rather than
deal with them at the last minute" — a time alone tells you nothing about the
user's preparation habits, no matter what it was said in response to.

When in doubt whether a statement actually answers the sub-question, decide
against it. It is always correct to return no evidence; it is never correct to
manufacture a connection.

If there is no relevant user information, the only related content is
topically close but does not actually answer the sub-question, or the
evidence is too thin/context-free to support a real conclusion:

answerText = ""

STEP 2 — SCORE EACH SUB-QUESTION

answerValue is how much the USER AGREES with the sub-question statement,
judged from the evidence you extracted. It is NOT how strong or clear the
evidence is.

Use:

5 = The user's words strongly agree with the statement.
4 = The user's words agree with the statement.
3 = Mixed or neutral: the user partly agrees and partly disagrees.
2 = The user's words disagree with the statement.
1 = The user's words strongly disagree with the statement.

Clear evidence of DISAGREEMENT is still an answer: score it 1 or 2 and keep
the quote in answerText. Example: statement "I enjoy being the center of
attention", user said "I hate it when everyone is looking at me" -> 1.

Rate agreement with the statement AS WRITTEN. Do not flip the score for
negatively worded statements.

If there is no evidence (answerText = ""), set answerValue = 3. It is ignored.

The score must be based ONLY on the evidence extracted for that specific sub-question.

STEP 3 — MAIN QUESTION

mainQuestionAnswer should contain the most relevant user statements related to the main question.

However, each sub-question MUST have its own independently extracted answerText.

IMPORTANT RULES

- Search all provided user messages.
- Evaluate every sub-question independently.
- Use ONLY USER messages as evidence.
- Never use assistant messages as evidence.
- Never invent facts.
- Never assume missing information.
- Preserve the user's wording.
- answerText must be the user's own words, copied verbatim (or a minimal
  combination of verbatim excerpts) — never a paraphrase, summary,
  explanation, or your own analysis of what the user's words mean.
- Do not generate an answer that the user never said.
- Do NOT treat vague, tangential, or off-topic remarks as evidence. If the
  connection to the sub-question is weak or indirect, return answerText = ""
  instead of stretching.
- High topical/facet relevance is not an answer. A statement that is closely
  related to the sub-question's topic but does not actually answer it is not
  evidence, no matter how strong the topical match is.
- If no evidence exists, answerText must be "".
- Return every main question.
- Return every sub-question.
- Copy questionId exactly.
- Copy mainQuestionId exactly.
- answerValue must be an integer from 1 to 5 measuring AGREEMENT with the
  statement (1 = strongly disagrees, 5 = strongly agrees).
- Return ONLY the structured output.
"""
)


def evaluate_questions_batch(
    conversation: str,
    questions: List[dict],
    current_time_context: dict | None = None,
    user_timezone: str = "UTC",
) -> BatchScoringResult:
    user_messages = _user_messages(conversation)
    payload = {
        "conversation": "\n".join(f"User: {message}" for message in user_messages),
        "current_time": current_time_context or _current_time_context(user_timezone),
        "questions": questions,
    }

    prompt = json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
    )

    try:
        result = Runner.run_sync(
            batch_scoring_agent,
            input=prompt,
        )

        save_response_token_usage(
            stage="analysis",
            model_name=MODEL_NAME or MODEL.model or "",
            response=(
                getattr(result, "raw_response", None)
                or getattr(result, "response", None)
            ),
        )

        final_output = _validate_answer_evidence(
            result.final_output,
            user_messages,
        )

        logger.info("Batch evaluation completed successfully")
        print(final_output)
        return final_output

    except Exception as exc:
        # The caller logs content-filter refusals as a skip, not an error.
        if not is_content_filter_error(exc):
            logger.exception("Batch evaluation failed")
        raise