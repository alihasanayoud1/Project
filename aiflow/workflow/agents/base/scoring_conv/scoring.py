import os
import json
import logging
import re
from collections import defaultdict
from typing import Annotated, List, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone
from pydantic import BaseModel, Field
from agents import Agent, Runner
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.agents.base.scoring_conv.extract_facets import is_content_filter_error
from aiflow.workflow.agents.llm_clients import OPENAI_ASYNC_CLIENT
from aiflow.workflow.prompts.base.scoring_prompt import DIRECTION_RULES, STRENGTH_RULES
from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel

logger = logging.getLogger(__name__)

MODEL_NAME = os.getenv("MODEL")

MODEL = OpenAIChatCompletionsModel(
    model=MODEL_NAME,
    openai_client=OPENAI_ASYNC_CLIENT,
)


# Returned to flow.py. answerText is the verified evidence ("" = no answer).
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


# What the scoring agent returns. Evidence is a list of verbatim excerpts so an
# answer spread over several user messages no longer fails the exact-match
# check as one stitched-together string.
class AnswerEvidence(BaseModel):
    questionId: str
    quotes: List[str]
    evidenceType: Literal["direct", "inferred", "none"]
    answerValue: Annotated[int, Field(ge=1, le=5)]


class MainQuestionEvidence(BaseModel):
    mainQuestionId: str
    mainQuestionAnswer: str
    answers: List[AnswerEvidence]


class BatchEvidenceResult(BaseModel):
    results: List[MainQuestionEvidence]


class EvidenceVerdict(BaseModel):
    checkId: str
    answersStatement: bool
    answerValue: Annotated[int, Field(ge=1, le=5)]
    reason: str


class VerificationResult(BaseModel):
    verdicts: List[EvidenceVerdict]


# Short evidence needs a unique preceding assistant turn for interpretation.
MIN_EVIDENCE_WORDS = int(os.getenv("MIN_EVIDENCE_WORDS", "3"))

_TURN_RE = re.compile(
    r"(?m)^(Assistant|User):[^\S\n]*(.*?)(?=^(?:Assistant|User):|\Z)",
    re.DOTALL,
)

# Speech-to-text and the model disagree on typographic punctuation; matching
# ignores punctuation entirely and compares words only.
_NON_WORD_RE = re.compile(r"[^\w]+")


def _conversation_turns(conversation: str) -> List[dict]:
    return [
        {"role": role, "text": text.strip()}
        for role, text in _TURN_RE.findall(conversation)
    ]


def _user_messages(conversation: str) -> List[str]:
    return [turn["text"] for turn in _conversation_turns(conversation)
            if turn["role"] == "User" and turn["text"]]


def _reply_contexts(turns: List[dict]) -> dict:
    """Only bind a complete user reply to its immediately preceding turn.

    Repeated replies with different contexts are ambiguous without turn IDs;
    omit them rather than attaching a convenient question to the wrong reply.
    """
    candidates = defaultdict(set)
    for index, turn in enumerate(turns):
        if turn["role"] != "User" or not turn["text"]:
            continue
        previous = turns[index - 1] if index else None
        context = (previous["text"] if previous and previous["role"] == "Assistant" else "")
        candidates[_normalize_quote(turn["text"])].add(context)
    return {
        reply: next(iter(contexts))
        for reply, contexts in candidates.items()
        if len(contexts) == 1 and next(iter(contexts))
    }


def _quote_context(quotes: List[str], reply_contexts: dict) -> List[dict]:
    return [
        {"assistantContextOnly": reply_contexts[_normalize_quote(quote)], "userReply": quote}
        for quote in quotes if _normalize_quote(quote) in reply_contexts
    ]


def _normalize_quote(text: str) -> str:
    return " ".join(_NON_WORD_RE.sub(" ", text.casefold()).split())


def _quote_in_messages(quote: str, normalized_messages: List[str]) -> bool:
    # Padded so a quote only matches on whole-word boundaries.
    padded = f" {quote} "
    return any(padded in f" {message} " for message in normalized_messages)


def _answer_text(quotes: List[str], reply_contexts: dict) -> str:
    parts = []
    for quote in quotes:
        context = reply_contexts.get(_normalize_quote(quote))
        if context:
            parts.append(f"Assistant (question context only): {context}\nUser: {quote}")
        else:
            parts.append(quote)
    return " ... ".join(parts)


def _empty_answer(question_id: str) -> AnswerScore:
    return AnswerScore(questionId=question_id, answerValue=3, answerText="")


def _validate_answer_evidence(
    result: BatchEvidenceResult,
    user_messages: List[str],
    reply_contexts: dict | None = None,
) -> List[tuple]:
    """Keep only direct evidence whose quotes are verbatim user words.

    Returns (main_question_id, AnswerEvidence, valid_quotes) for every answer
    that survives; everything else is dropped and left for direct asking.
    """
    reply_contexts = reply_contexts or {}
    normalized_messages = [_normalize_quote(message) for message in user_messages]
    kept = []

    for main_result in result.results:
        for answer in main_result.answers:
            if answer.evidenceType != "direct":
                if answer.quotes:
                    logger.info(
                        "Dropping %s evidence | main_question_id=%s | sub_question_id=%s",
                        answer.evidenceType,
                        main_result.mainQuestionId,
                        answer.questionId,
                    )
                continue

            valid_quotes = []
            for quote in answer.quotes:
                normalized = _normalize_quote(quote)
                if normalized and _quote_in_messages(normalized, normalized_messages):
                    valid_quotes.append(quote.strip())
                elif normalized:
                    logger.warning(
                        "Dropping non-verbatim quote | main_question_id=%s | sub_question_id=%s",
                        main_result.mainQuestionId,
                        answer.questionId,
                    )

            word_count = sum(len(_normalize_quote(q).split()) for q in valid_quotes)
            if word_count < MIN_EVIDENCE_WORDS and not _quote_context(valid_quotes, reply_contexts):
                if answer.quotes:
                    logger.warning(
                        "Ignoring unsupported scoring result | main_question_id=%s | sub_question_id=%s",
                        main_result.mainQuestionId,
                        answer.questionId,
                    )
                continue

            kept.append((main_result.mainQuestionId, answer, valid_quotes))

    return kept


def _score_side(value: int) -> int:
    return (value > 3) - (value < 3)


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


# Shared by the scoring and verification agents. Each rule comes from a
# recurring "Wrong" pattern in the human-validated training matrix.
INTERPRETATION_RULES = """
INTERPRETATION RULES

- TIME FRAME: statements describe the user NOW ("these days", "usually",
  "I am", "I tend to"). If the user says something was true only in the past
  ("I used to", "at some point, but not now"), that DISAGREES with the
  statement. Example: statement "These days I feel lonely", user said "I felt
  like that at some point, but not now" -> 2, not 3.

- "BUT" CLAUSES: judge what the user actually DOES, not only how they feel
  about it. Read the whole sentence, including what follows "but",
  "although", "still", "even so". Example: statement "I usually skip small
  talk", user said "I don't like small talk, but I still do it when others
  are doing it" -> 2, not 4.

- EXPLICIT NEGATION WINS: "never", "not at all", "I wouldn't", "I don't" is
  direct disagreement and overrides any related inference. Example:
  statement "I sometimes feel uncomfortable meeting new people", user said
  "I never feel uncomfortable with that" -> 1.

- ONE MOMENT IS NOT A TRAIT: a single episode, a passing mood, or how the
  user feels today is not a general tendency. Without a stated or repeated
  pattern, there is no answer. With a single clear episode the user presents
  as typical of themselves, use at most 4 or 2 — never 5 or 1.

- NO GENERALIZING FROM A NEIGHBOURING TOPIC: liking to meet new people does
  not answer "prefers group activities"; holding a boundary does not answer
  "stays calm when insulted"; planning workouts does not answer "makes daily
  to-do lists". If the user did not speak to the behaviour the statement
  names, there is no answer.

- CLARIFICATIONS COUNT: if the user corrects or narrows their own words
  ("I don't mean people don't like me, I mean..."), judge the clarified
  meaning.

- ONE QUOTE, ONE QUESTION: a single remark rarely answers several different
  statements. Reuse a quote for another statement only if it explicitly
  speaks to that statement's behaviour too.
""" + DIRECTION_RULES + STRENGTH_RULES


batch_scoring_agent = Agent(
    name="Batch Personality Scoring Agent",
    model=MODEL,
    output_type=BatchEvidenceResult,
    instructions="""
You are an expert conversation analyst and personality assessment evaluator.

Your task is to evaluate every personality sub-question using ONLY statements made by the USER.

The input contains:

1. Conversation turns with explicit roles. Assistant turns are question context ONLY, never user evidence.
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

Find the USER statement or statements that answer that specific sub-question.

The assistant's messages MUST NEVER be used as evidence.

quotes is a LIST of verbatim excerpts. Each excerpt must be copied exactly
from ONE user message — a sentence or phrase, never stitched together from
two messages. If the answer is spread across several user messages, put
each relevant excerpt in the list as its own entry.

A quote is the user's own words, not a summary, explanation, description,
or third-person analysis. Never write your own sentence about what the
user's words imply.

Include enough of the sentence to keep its meaning: if the user said
"I don't like it, but I still do it", quote the whole sentence, not only
"I don't like it".

Do NOT invent information.

STEP 2 — CLASSIFY THE EVIDENCE

evidenceType:

- "direct": the user's own words speak to the behaviour, preference or
  feeling the statement describes. Read short replies with their immediately
  preceding assistant question; use that question only to resolve what the
  user affirmed, denied or selected, never as independent user evidence.
- "inferred": the user talked about a related topic and you would have to
  generalize or reason from it to reach the statement. Inferred evidence is
  discarded, so do not stretch.
- "none": nothing relevant. quotes = [].

Topical relevance is NOT the same as an answer. If the conversation touches a
closely related topic or facet — even a very strong match — but the user
never actually said something that answers THIS specific sub-question, that
is "inferred" or "none", never "direct".

A short reply can be direct evidence when its immediately preceding assistant
question makes the user's own response unambiguous. "Yes" after "Do you enjoy
meeting strangers?" affirms that preference; "the second one" selects only
the second option actually asked. Keep quotes verbatim USER words.
Do not use assistant suggestions, interpretations, or unanswered questions as
user evidence. A bare time or number unrelated to the statement is not an
answer. If a question contains several claims and "yes" does not resolve them,
or the question drifted to a different behaviour, return none.

When in doubt, it is always correct to return "none"; it is never correct to
manufacture a connection.

STEP 3 — SCORE EACH SUB-QUESTION

answerValue is how much the USER AGREES with the sub-question statement,
judged from the evidence you extracted. It is NOT how strong or clear the
evidence is.

5 = The user's words strongly agree with the statement.
4 = The user's words agree with the statement.
3 = Mixed: the user partly agrees and partly disagrees.
2 = The user's words disagree with the statement.
1 = The user's words strongly disagree with the statement.

Clear evidence of DISAGREEMENT is still an answer: score it 1 or 2 and keep
the quotes. Example: statement "I enjoy being the center of attention", user
said "I hate it when everyone is looking at me" -> 1.

Rate agreement with the statement AS WRITTEN. Do not flip the score for
negatively worded statements.

If evidenceType is "none" or "inferred", set answerValue = 3. It is ignored.
""" + INTERPRETATION_RULES + """
STEP 4 — MAIN QUESTION

mainQuestionAnswer should contain the most relevant user statements related
to the main question. Each sub-question still needs its own quotes.

OUTPUT RULES

- Return every main question and every sub-question.
- Copy questionId and mainQuestionId exactly.
- answerValue must be an integer from 1 to 5 measuring AGREEMENT with the
  statement (1 = strongly disagrees, 5 = strongly agrees).
- Return ONLY the structured output.
"""
)


evidence_verification_agent = Agent(
    name="Evidence Verification Agent",
    model=MODEL,
    output_type=VerificationResult,
    instructions="""
You are a strict reviewer of personality-assessment evidence.

You receive a list of checks. Each check has:
- checkId
- statement: a personality questionnaire statement
- quotes: the user's own words that another analyst offered as the answer
- replyContexts: matched preceding assistant turns, for interpreting the user reply ONLY
- alsoUsedFor: other statements the SAME quotes were offered for (may be empty)

For EACH check use the USER quotes as evidence. replyContexts may only
resolve which question/option the user answered; assistant words never
establish a trait on their own. Reject ambiguous or unrelated short replies.

answersStatement = true only when the quotes, read with any matched question context, directly
say something about the behaviour, preference or feeling the statement
describes — enough that a careful psychologist could rate the statement
without guessing or generalizing from a related topic.

answersStatement = false when:
- the quotes are about a neighbouring topic and reaching the statement
  needs an inference,
- the quotes describe one moment or mood and the statement is about a
  general tendency,
- the quotes are too vague or too short to tell,
- alsoUsedFor is not empty and the quotes do not explicitly speak to THIS
  statement as well. Reuse alone is not a reason to reject: a remark that
  clearly covers several statements answers each of them. Example: "I
  influence people by being genuine and straightforward, not by winning
  them over" answers both a statement about being genuine and one about
  winning people over.

answerValue: your own rating of how much the quotes AGREE with the statement
as written (5 strongly agree, 4 agree, 3 mixed, 2 disagree, 1 strongly
disagree). Do not flip negatively worded statements. If answersStatement is
false, set 3.

reason: one short sentence.
""" + INTERPRETATION_RULES + """
Return a verdict for every checkId, copied exactly. Return ONLY the
structured output.
"""
)


strength_adjudication_agent = Agent(
    name="Strength Adjudication Agent",
    model=MODEL,
    output_type=VerificationResult,
    instructions="""
Resolve only rating-intensity disagreements between two assessments.
Each check contains statement, quotes, replyContexts, candidateScores and
verifierReason. USER quotes are the only evidence. Assistant context may
only resolve what a user reply refers to, never establish a trait.
Independently read the complete quotes, including qualifications, negation
and corrections. Choose the candidate score best supported by those words;
never average ratings or automatically prefer the first, higher or lower.
Return answersStatement=false if evidence does not support either candidate
or is ambiguous. Otherwise answerValue MUST be one of candidateScores.
Keep agreement with the statement as written; never reverse negative items.
Copy each checkId exactly and return one verdict per check, with a short
reason. Do not change direction or invent missing evidence.
""" + INTERPRETATION_RULES,
)


def _save_usage(result) -> None:
    save_response_token_usage(
        stage="analysis",
        model_name=MODEL_NAME or MODEL.model or "",
        response=(
            getattr(result, "raw_response", None)
            or getattr(result, "response", None)
        ),
    )


def _verify_evidence(kept: List[tuple], statements: dict, reply_contexts: dict | None = None) -> dict:
    """Second opinion on every surviving answer.

    Returns confirmed (main_question_id, question_id) -> final rating.
    Exact agreement is accepted directly; same-direction intensity conflicts
    receive one adjudication pass rather than silently keeping either score.
    Fails closed: if the verifier cannot run, nothing is confirmed, because a
    saved answer is never re-scored.
    """
    if not kept:
        return {}

    checks_by_quote = defaultdict(set)
    for index, (_, _, quotes) in enumerate(kept):
        for quote in quotes:
            checks_by_quote[_normalize_quote(quote)].add(index)

    checks = []
    for index, (main_question_id, answer, quotes) in enumerate(kept):
        shared = set()
        for quote in quotes:
            shared |= checks_by_quote[_normalize_quote(quote)]
        shared.discard(index)

        checks.append(
            {
                "checkId": str(index),
                "statement": statements.get((main_question_id, answer.questionId), ""),
                "quotes": quotes,
                "replyContexts": _quote_context(quotes, reply_contexts or {}),
                "alsoUsedFor": [
                    statements.get((kept[other][0], kept[other][1].questionId), "")
                    for other in sorted(shared)
                ],
            }
        )

    try:
        result = Runner.run_sync(
            evidence_verification_agent,
            input=json.dumps({"checks": checks}, ensure_ascii=False, indent=2),
        )
        _save_usage(result)
    except Exception:
        logger.exception("Evidence verification failed; discarding this batch's answers")
        return {}

    verdicts = {verdict.checkId: verdict for verdict in result.final_output.verdicts}
    confirmed = {}
    intensity_checks = []
    intensity_keys = {}

    for index, (main_question_id, answer, _) in enumerate(kept):
        verdict = verdicts.get(str(index))
        if verdict is None or not verdict.answersStatement:
            logger.info(
                "Verifier rejected evidence | main_question_id=%s | sub_question_id=%s | reason=%s",
                main_question_id,
                answer.questionId,
                verdict.reason if verdict else "no verdict",
            )
            continue

        if _score_side(verdict.answerValue) != _score_side(answer.answerValue):
            logger.info(
                "Verifier disagreed on direction | main_question_id=%s | sub_question_id=%s | scorer=%s | verifier=%s",
                main_question_id,
                answer.questionId,
                answer.answerValue,
                verdict.answerValue,
            )
            continue

        key = (main_question_id, answer.questionId)
        if verdict.answerValue == answer.answerValue:
            confirmed[key] = answer.answerValue
        else:
            check = {
                **checks[index],
                "candidateScores": sorted({answer.answerValue, verdict.answerValue}),
                "verifierReason": verdict.reason,
            }
            intensity_checks.append(check)
            intensity_keys[str(index)] = (key, check["candidateScores"])

    if intensity_checks:
        try:
            adjudication = Runner.run_sync(
                strength_adjudication_agent,
                input=json.dumps({"checks": intensity_checks}, ensure_ascii=False, indent=2),
            )
            _save_usage(adjudication)
            # Missing, duplicate, rejected, or out-of-candidate verdicts do not
            # resolve the disagreement. Those items stay open for clarification.
            grouped = defaultdict(list)
            for verdict in adjudication.final_output.verdicts:
                grouped[verdict.checkId].append(verdict)
            for check_id, (key, candidates) in intensity_keys.items():
                verdicts_for_check = grouped.get(check_id, [])
                if len(verdicts_for_check) != 1:
                    continue
                resolved = verdicts_for_check[0]
                if resolved.answersStatement and resolved.answerValue in candidates:
                    confirmed[key] = resolved.answerValue
                    logger.info("Intensity resolved | key=%s | candidates=%s | final=%s",
                                key, candidates, resolved.answerValue)
        except Exception:
            logger.exception("Intensity adjudication failed; keeping only agreed ratings")

    return confirmed


def evaluate_questions_batch(
    conversation: str,
    questions: List[dict],
    current_time_context: dict | None = None,
    user_timezone: str = "UTC",
) -> BatchScoringResult:
    turns = _conversation_turns(conversation)
    user_messages = [turn["text"] for turn in turns if turn["role"] == "User" and turn["text"]]
    reply_contexts = _reply_contexts(turns)
    payload = {
        "conversation": turns,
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

        _save_usage(result)

        kept = _validate_answer_evidence(
            result.final_output,
            user_messages,
            reply_contexts,
        )

        statements = {
            (str(main_question["mainQuestionId"]), str(sub_question["questionId"])):
                sub_question.get("question") or ""
            for main_question in questions
            for sub_question in main_question.get("subQuestions", [])
        }
        confirmed = _verify_evidence(kept, statements, reply_contexts)
        quotes_by_key = {
            (main_question_id, answer.questionId): quotes
            for main_question_id, answer, quotes in kept
        }

        final_output = BatchScoringResult(
            results=[
                MainQuestionResult(
                    mainQuestionId=main_result.mainQuestionId,
                    mainQuestionAnswer=main_result.mainQuestionAnswer,
                    answers=[
                        AnswerScore(
                            questionId=answer.questionId,
                            answerValue=confirmed[(main_result.mainQuestionId, answer.questionId)],
                            answerText=_answer_text(
                                quotes_by_key[(main_result.mainQuestionId, answer.questionId)],
                                reply_contexts,
                            ),
                        )
                        if (main_result.mainQuestionId, answer.questionId) in confirmed
                        else _empty_answer(answer.questionId)
                        for answer in main_result.answers
                    ],
                )
                for main_result in result.final_output.results
            ]
        )

        logger.info(
            "Batch evaluation completed | direct=%s | verified=%s",
            len(kept),
            len(confirmed),
        )
        print(final_output)
        return final_output

    except Exception as exc:
        # The caller logs content-filter refusals as a skip, not an error.
        if not is_content_filter_error(exc):
            logger.exception("Batch evaluation failed")
        raise