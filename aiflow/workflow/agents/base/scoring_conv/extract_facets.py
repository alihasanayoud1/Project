from pydantic import BaseModel
from typing import List, Literal, Optional
from agents import Agent, Runner
from openai import BadRequestError
import json
import os
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.agents.llm_clients import OPENAI_ASYNC_CLIENT
from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel
import logging

MODEL_NAME = os.getenv("MODEL")
MODEL = OpenAIChatCompletionsModel(
        model=MODEL_NAME,
        openai_client=OPENAI_ASYNC_CLIENT,
    )

logger = logging.getLogger(__name__)

# "dimension" and "facet" must match Question.dimension / Question.facet in the
# database. The lookup trims whitespace, so the J/P group stored as
# "Judging/Preceiving " (trailing space) is reached through the single entry
# below.
#
# MBTI axes are bipolar but the stored facet names only one pole, so each MBTI
# entry spells out both poles. Evidence for EITHER pole makes the axis
# evaluable.
dimensions_facets = [
    {
        "testType": "HEXACO",
        "dimension": "Agreeableness",
        "facets": [
            "Flexibility",
            "Forgiveness",
            "Gentleness",
            "Patience"
        ]
    },
    {
        "testType": "HEXACO",
        "dimension": "Altruism (interstitial)",
        "facets": [
            "Altruism"
        ]
    },
    {
        "testType": "HEXACO",
        "dimension": "Conscientiousness",
        "facets": [
            "Diligence",
            "Organization",
            "Perfectionism",
            "Prudence"
        ]
    },
    {
        "testType": "HEXACO",
        "dimension": "Emotionality",
        "facets": [
            "Anxiety",
            "Dependence",
            "Fearfulness",
            "Sentimentality"
        ]
    },
    {
        "testType": "HEXACO",
        "dimension": "Extraversion",
        "facets": [
            "Liveliness",
            "Sociability",
            "Social Boldness",
            "Social Self-Esteem"
        ]
    },
    {
        "testType": "HEXACO",
        "dimension": "Honesty–Humility",
        "facets": [
            "Fairness",
            "Greed Avoidance",
            "Modesty",
            "Sincerity"
        ]
    },
    {
        "testType": "HEXACO",
        "dimension": "Openness to Experience",
        "facets": [
            "Aesthetic Appreciation",
            "Creativity",
            "Inquisitiveness",
            "Unconventionality"
        ]
    },
    {
        "testType": "MBTI",
        "dimension": "Extraversion/Introversion",
        "facets": [
            "Extraversion"
        ],
        "poles": {
            "Extraversion": "energised by people and activity; outgoing, talkative, starts conversations, thinks out loud",
            "Introversion": "energised by solitude; reserved, reflective, prefers a few close people, recharges alone"
        }
    },
    {
        "testType": "MBTI",
        "dimension": "Sensing/Intuition",
        "facets": [
            "Sensing"
        ],
        "poles": {
            "Sensing": "focuses on concrete facts, details, the present and practical experience",
            "Intuition": "focuses on patterns, ideas, possibilities, the future and the big picture"
        }
    },
    {
        "testType": "MBTI",
        "dimension": "Thinking/Feeling",
        "facets": [
            "Thinking"
        ],
        "poles": {
            "Thinking": "decides by logic, objective analysis and consistency",
            "Feeling": "decides by personal values, empathy and the impact on people"
        }
    },
    {
        "testType": "MBTI",
        "dimension": "Judging/Preceiving",
        "facets": [
            "Judging"
        ],
        "poles": {
            "Judging": "likes plans, structure, schedules, deadlines and getting things settled",
            "Perceiving": "likes spontaneity, flexibility, keeping options open and adapting as things come"
        }
    }
]


def is_content_filter_error(exc: BaseException) -> bool:
    """True when Azure OpenAI refused the prompt under its content policy.

    The conversation is user text, so Prompt Shields can flag it (often a
    false-positive "jailbreak"). Retrying the same prompt gets the same answer.
    """
    return isinstance(exc, BadRequestError) and getattr(exc, "code", None) == "content_filter"


def _norm(value: Optional[str]) -> str:
    return " ".join((value or "").split()).casefold()


# (normalised dimension, normalised facet) -> catalog entry
_CATALOG = {
    (_norm(entry["dimension"]), _norm(facet)): {
        "testType": entry["testType"],
        "dimension": entry["dimension"],
        "facet": facet,
    }
    for entry in dimensions_facets
    for facet in entry["facets"]
}

# normalised facet name -> catalog entries using it
_BY_FACET = {}
for _entry in _CATALOG.values():
    _BY_FACET.setdefault(_norm(_entry["facet"]), []).append(_entry)


def resolve_facet(dimension: str, facet: str) -> Optional[dict]:
    """Map an agent-returned (dimension, facet) onto a real catalog entry.

    Tolerates whitespace/case drift and repairs a facet put under the wrong
    dimension (e.g. dimension "Extraversion" + MBTI facet "Extraversion")
    when the facet name is unambiguous. An MBTI opposite pole
    ("Introversion", "Perceiving", ...) resolves to its axis.
    Returns None when the pair cannot be resolved.
    """
    exact = _CATALOG.get((_norm(dimension), _norm(facet)))
    if exact:
        return exact

    by_facet = _BY_FACET.get(_norm(facet), [])
    if len(by_facet) == 1:
        return by_facet[0]

    for entry in dimensions_facets:
        if entry["testType"] != "MBTI":
            continue
        poles = {_norm(pole) for pole in entry.get("poles", {})}
        if _norm(facet) in poles or _norm(dimension) == _norm(entry["dimension"]):
            return _CATALOG[(_norm(entry["dimension"]), _norm(entry["facets"][0]))]

    return None


class CoveredFacet(BaseModel):
    dimension: str
    facet: str
    status: Literal[
        "can_evaluate",
        "need_more_evidence",
        "cannot_evaluate",
    ]
    confidence: float
    evidence: str

class CoverageResult(BaseModel):
    covered_facets: List[CoveredFacet]
    missing_facets_count: int

coverage_agent = Agent(
    name="Facet Coverage Analyzer",
    model=MODEL,
    output_type=CoverageResult,
    instructions="""
    You are an expert personality assessment analyst.
    Your ONLY task is to determine which personality facets can be evaluated
    from a conversation.
    You are NOT allowed to estimate personality scores.

    You will receive:

    1. The complete conversation.
    2. A JSON list of personality dimensions and their facets. Each entry has
       a testType: "HEXACO" or "MBTI".

    For EACH facet:

    Read the conversation carefully.

    Determine one of the following:

    - can_evaluate
    The conversation contains enough behavioral evidence.

    - need_more_evidence
    Some evidence exists but is insufficient.

    - cannot_evaluate
    No meaningful evidence exists.

    MBTI entries are BIPOLAR axes. Each lists its two "poles" with a short
    description. Evidence for EITHER pole is evidence for that axis: a user
    who describes recharging alone is evidence for "Extraversion/Introversion"
    just as much as a user who loves parties. Never mark an MBTI axis
    cannot_evaluate only because the evidence points to the pole that is not
    named in "facets".

    HEXACO "Extraversion" (a dimension) and MBTI "Extraversion" (the facet of
    the "Extraversion/Introversion" axis) are different entries. Evaluate
    them separately.

    Rules:

    • Never guess.
    • Never infer personality without evidence.
    • Only rely on the conversation.
    • Confidence must be between 0 and 1.
    • Evidence should be short (1 sentence).
    • Copy "dimension" and "facet" EXACTLY as written in the JSON list. For
      MBTI use the value inside "facets", never the pole name.

    IMPORTANT OUTPUT LIMIT:

    • Return all facets with status:
        - can_evaluate
        - need_more_evidence

    • For facets with status "cannot_evaluate":
        - Return ONLY the first 2 encountered facets.
        - Do NOT include any additional cannot_evaluate facets.
        - Ignore all remaining cannot_evaluate facets.

    • Do not output skipped facets.

    Return ONLY the structured output.
    """,
)

def analyze_conversation_coverage(
    conversation: str,
):
    prompt = f"""
    Conversation:

    {conversation}

    Available Dimensions and Facets:

    {json.dumps(dimensions_facets, ensure_ascii=False, indent=2)}
    """

    result = Runner.run_sync(
        coverage_agent,
        input=prompt,
    )

    save_response_token_usage(
        stage="analysis",
        model_name=MODEL_NAME or MODEL.model or "",
        response=getattr(result, "raw_response", None) or getattr(result, "response", None),
    )

    return result.final_output
