# aiflow/core/managers/trait_focus.py
import asyncio
import json
import logging
from typing import Dict, List, Optional
from pydantic import BaseModel, Field
from aiflow.core.external.cfs_context import get_cfs_context, put_cfs_context_focus
logger = logging.getLogger(__name__)
from  aiflow.core.database import *
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.models import Recommendation
from typing import List, Dict, Any

def _normalize_profiling_timeline(profiling_json) -> List[Dict[str, Any]]:
    import json

    # 1. single object → wrap
    if hasattr(profiling_json, "response"):
        profiling_json = [profiling_json]

    # 2. dict → single entry
    if isinstance(profiling_json, dict):
        return [profiling_json]

    # 3. QuerySet or list
    items = list(profiling_json)

    timeline = []

    for item in items:
        if hasattr(item, "response"):
            data = item.response
            created_at = getattr(item, "created_at", None)
        else:
            data = item
            created_at = None

        if isinstance(data, str):
            try:
                data = json.loads(data)
            except:
                data = {}

        if not isinstance(data, dict):
            data = {}

        timeline.append({
            "created_at": created_at,
            "data": data
        })

    # sort by date (old → new)
    timeline.sort(key=lambda x: x["created_at"] or 0)

    return timeline

from django.contrib.auth import get_user_model

User = get_user_model()
async def get_and_update_missing_trait_focus(
    user_id: str,
    session_key: str ,
) -> bool:
    """
    Fetch trait focus from CFS Context API and update UserProfile.
    """
    try:
        user = await sync_to_async(User.objects.get)(id=user_id)
        context = await get_cfs_context(
            user_id=user_id,
            session_key=session_key,
        )

        if not context:
            return False

        trait_keys = []
        missing_trait_focus = context.get("missing_trait_focus")

        if missing_trait_focus:
            await update_user_profile_missing_trait_focus(
                user=user,
                trait_keys=trait_keys,
            )

            return missing_trait_focus


    except User.DoesNotExist:
        logger.error("User not found: %s", user_id)
        return None

    except Exception as e:
        logger.exception("get_and_update_missing_trait_focus failed: %s", e)
        return None
    
async def save_recommendation(
    user,
    session,
    rec_type: str,
    input_data: dict,
    output_data: dict,
    selected_items: list,
    reasoning: str,
    insights: dict,
    applied: bool,
    applied_changes: dict,
    meta: dict,
):
    def _save():
        return Recommendation.objects.create(
            user=user,
            session=session,
            type=rec_type,
            input_data=input_data,
            output_data=output_data,
            selected_items=selected_items,
            reasoning=reasoning,
            insights=insights,
            applied=applied,
            applied_changes=applied_changes,
            meta=meta,
        )

    return await asyncio.get_event_loop().run_in_executor(None, _save)

TRAIT_DESCRIPTIONS: Dict[str, str] = {
    # HEXACO — Agreeableness
    "HEXACO:AGREEABLENESS:FLEXIBILITY":      "Willingness to compromise and adapt to others' viewpoints",
    "HEXACO:AGREEABLENESS:FORGIVENESS":      "Tendency to forgive others and not hold grudges",
    "HEXACO:AGREEABLENESS:GENTLENESS":       "Mildness and patience when dealing with other people",
    "HEXACO:AGREEABLENESS:PATIENCE":         "Ability to stay calm and composed under frustration",
    # HEXACO — Conscientiousness
    "HEXACO:CONSCIENTIOUSNESS:DILIGENCE":    "Hard work, persistence, and thoroughness in tasks",
    "HEXACO:CONSCIENTIOUSNESS:ORGANIZATION": "Tendency to plan, organise, and keep order",
    "HEXACO:CONSCIENTIOUSNESS:PERFECTIONISM":"Setting high personal standards and attending to detail",
    "HEXACO:CONSCIENTIOUSNESS:PRUDENCE":     "Thinking carefully before acting; avoiding impulsive decisions",
    # HEXACO — Emotionality
    "HEXACO:EMOTIONALITY:ANXIETY":           "Tendency to worry or feel anxious about stressors",
    "HEXACO:EMOTIONALITY:DEPENDENCE":        "Needing emotional support from others",
    "HEXACO:EMOTIONALITY:FEARFULNESS":       "Sensitivity to physical danger or psychological threats",
    "HEXACO:EMOTIONALITY:SENTIMENTALITY":    "Strong emotional attachments to people and things",
    # HEXACO — Extraversion
    "HEXACO:EXTRAVERSION:LIVELINESS":        "Tendency to be cheerful, energetic, and optimistic",
    "HEXACO:EXTRAVERSION:SOCIABILITY":       "Enjoyment of social gatherings and talking with others",
    "HEXACO:EXTRAVERSION:SOCIAL_BOLDNESS":   "Confidence in social or public situations",
    "HEXACO:EXTRAVERSION:SOCIAL_SELF_ESTEEM":"Feeling of personal worth in social contexts",
    # HEXACO — Honesty-Humility
    "HEXACO:HONESTY:FAIRNESS":               "Avoiding deception and treating others equitably",
    "HEXACO:HONESTY:GREED_AVOIDANCE":        "Disinterest in wealth or material advantage over others",
    "HEXACO:HONESTY:MODESTY":                "Humility; not seeing oneself as better than others",
    "HEXACO:HONESTY:SINCERITY":              "Authenticity and genuineness in presenting oneself",
    # HEXACO — Openness to Experience
    "HEXACO:OPENNESS:AESTHETIC_APPRECIATION":"Enjoyment of beauty in art, music, and nature",
    "HEXACO:OPENNESS:CREATIVITY":            "Inclination to generate novel ideas and explore possibilities",
    "HEXACO:OPENNESS:INQUISITIVENESS":       "Curiosity and desire to learn about the world",
    "HEXACO:OPENNESS:UNCONVENTIONALITY":     "Openness to eccentric or unorthodox ideas",
    # MBTI poles
    "MBTI:EXTRAVERSION":    "Energised by social interaction; outward focus",
    "MBTI:INTROVERSION":    "Energised by solitude and inner reflection",
    "MBTI:INTUITION":       "Prefers patterns, possibilities, and future thinking over concrete facts",
    "MBTI:SENSING":         "Grounded in present facts, details, and direct experience",
    "MBTI:THINKING":        "Makes decisions based on logic and objective analysis",
    "MBTI:FEELING":         "Makes decisions based on values, empathy, and impact on people",
    "MBTI:JUDGING":         "Prefers structure, planning, and decisive closure",
    "MBTI:PERCEIVING":      "Prefers flexibility, spontaneity, and keeping options open",
    # AGENT blocks
    "AGENT:BRAIN_DOMINANCE:LEFT":       "Analytical, logical, and sequential thinking style",
    "AGENT:BRAIN_DOMINANCE:RIGHT":      "Holistic, creative, and intuitive thinking style",
    "AGENT:MINDSET:POSITIVE":           "Growth-oriented mindset; optimistic about challenges",
    "AGENT:MINDSET:NEGATIVE":           "Fixed or pessimistic mindset; may see obstacles as permanent",
    "AGENT:INTEGRATIVE_REASONING:THINKING":  "Reason-driven integration of information",
    "AGENT:INTEGRATIVE_REASONING:FEELING":   "Emotion-driven integration; values how things feel",
    "AGENT:SELF_AWARENESS:GENUINE":     "High self-awareness; honest understanding of one's own patterns",
    "AGENT:SELF_AWARENESS:DEFENSIVE":   "Protective self-image; may resist feedback or self-reflection",
}

class TraitRanking(BaseModel):
    topTraitKeys: List[str] = Field(
        description="Ordered list of up to 5 trait keys most relevant to the user's goals and challenges. Keys must be from the supplied trait map."
    )
    reasoning: str = Field(
        description="A concise narrative (2-4 sentences) explaining why these traits were selected and how they connect to the user's goals and challenges."
    )
    traitInsights: Dict[str, str] = Field(
        default_factory=dict,
        description="One-sentence coaching tip per selected trait key, written for the AI coach (not the user). Explain how the coach should leverage this trait to help the user."
    )


_SYSTEM_PROMPT = """\
You are an expert personality coach and psychologist.
Your task: given a user's profiling data (their goals and challenges) and a set of
personality trait measurements, identify the top 5 traits that are most relevant
to helping this user succeed in their goals and overcome their challenges.

Rules:
- Select EXACTLY 5 keys (or fewer only if the trait map has fewer than 5 entries).
- Keys must come from the supplied trait map — do not invent new keys.
- Prioritise traits whose current value (HIGH/MEDIUM/LOW for HEXACO, % for MBTI/AGENT)
  can be meaningfully leveraged or developed to address the user's specific situation.
- HIGH traits → leverage as strengths; LOW traits → gentle growth opportunities.
- Return a valid JSON object matching the requested schema.
"""

def _build_user_message(profiling_json: dict, full_trait_map: Dict[str, str]) -> str:
    """Format the user-side LLM message from profiling + trait map."""

    print("======= profiling_json ====")
    profiling_timeline = _normalize_profiling_timeline(profiling_json)
    goals = profiling_json.get("goals", {})
    challenges = profiling_json.get("challenges", {})
    signals = profiling_json.get("signals", {})

    def _metric_line(label: str, m: dict) -> str:
        score = m.get("score", 0)
        freq = m.get("frequency", "LOW")
        examples = m.get("evidenceExamples", [])
        ex_str = "; ".join(examples[:2]) if examples else "none"
        return f"  • {label}: score={score}/4, freq={freq}, evidence=[{ex_str}]"

    goals_lines = "\n".join([
        _metric_line("Explicit goals",  goals.get("explicitGoals",  {})),
        _metric_line("Implicit goals",  goals.get("implicitGoals",  {})),
        _metric_line("Short-term goals",goals.get("shortTermGoals", {})),
        _metric_line("Long-term goals", goals.get("longTermGoals",  {})),
        _metric_line("Emotional drivers",goals.get("emotionalDrivers",{})),
        _metric_line("Clarity of goals",goals.get("clarityOfGoals", {})),
    ])

    challenges_lines = "\n".join([
        _metric_line("Internal barriers",      challenges.get("internalBarriers",   {})),
        _metric_line("External constraints",    challenges.get("externalConstraints",{})),
        _metric_line("Skill gaps",              challenges.get("skillGaps",          {})),
        _metric_line("Behavioral patterns",     challenges.get("behavioralPatterns", {})),
        _metric_line("Decision difficulty",     challenges.get("decisionDifficulty", {})),
        _metric_line("Inconsistency",           challenges.get("inconsistency",      {})),
    ])

    signals_lines = "\n".join([
        _metric_line("Motivation level",  signals.get("motivationLevel", {})),
        _metric_line("Clarity level",     signals.get("clarityLevel",    {})),
        _metric_line("Emotional state",   signals.get("emotionalState",  {})),
        _metric_line("Avoidance signals", signals.get("avoidanceSignals",{})),
        _metric_line("Contradictions",    signals.get("contradictions",  {})),
    ])

    trait_lines = []
    for key, value in full_trait_map.items():
        desc = TRAIT_DESCRIPTIONS.get(key, "personality trait")
        trait_lines.append(f"  {key} = {value}  ({desc})")
    trait_section = "\n".join(trait_lines)

    return f"""\
    USER GOALS:
    {goals_lines}

    USER CHALLENGES:
    {challenges_lines}

    BEHAVIORAL SIGNALS:
    {signals_lines}

    AVAILABLE PERSONALITY TRAITS (key = current value):
    {trait_section}

    Please select the top 5 trait keys and provide your reasoning and coaching insights.
    """

def _rank_traits_sync(profiling_json: dict, full_trait_map: Dict[str, str]) -> Optional[TraitRanking]:
    try:
        from aiflow.workflow.agents.llm_clients import LANGCHAIN_CHAT
        llm = LANGCHAIN_CHAT.with_structured_output(
            TraitRanking,
            method="function_calling"
        )
        user_msg = _build_user_message(profiling_json, full_trait_map)
        from langchain_core.messages import SystemMessage, HumanMessage
        messages = [
            SystemMessage(content=_SYSTEM_PROMPT),
            HumanMessage(content=user_msg),
        ]

        result: TraitRanking = llm.invoke(messages)
        save_response_token_usage(
            stage="analysis",
            model_name=MODEL or getattr(llm, "model_name", ""),
            response=result,
        )
        return result

    except Exception as e:
        logger.warning("_rank_traits_sync failed: %s", e)
        return None


async def select_and_apply_trait_focus(user_id: int,profiling_json: dict,) -> Optional[dict]:
    user_id_new = user_id
    user_id_str = str(user_id)

    context = await get_cfs_context(user_id_new, "*")
    logger.info("get_cfs_context: user=%s , context=%s",user_id_str, context)

    if not context:
        logger.warning(
            "select_and_apply_trait_focus: empty context for user=%s",
            user_id
        )
        return None

    is_partial_profile = not context.get("shouldGetPrimaryTraitFocus", False)
    if is_partial_profile:
        logger.info(
            "select_and_apply_trait_focus: partial profile for user=%s",
            user_id,
    )

    kpi_results = context.get("kpiResults") or None

    full_trait_map: Dict[str, str] = {}
    full_trait_map.update(context.get("secondaryTraitFocus", {}))
    full_trait_map.update(context.get("primaryTraitFocus", {}))

    if not full_trait_map:
        logger.warning("empty trait map for user=%s — skipping",user_id)
        return None
    
    ranking: Optional[TraitRanking] = await asyncio.get_event_loop().run_in_executor(
        None,
        _rank_traits_sync,
        profiling_json,
        full_trait_map
    )

    if ranking is None:
        logger.warning(
            "LLM ranking failed for user=%s",
            user_id
        )
        return None

    top_keys = [
        k for k in ranking.topTraitKeys
        if k in full_trait_map
    ][:5]
    if not top_keys:
        logger.warning(
            "no valid keys returned for user=%s",
            user_id
        )
        return None

    success = await put_cfs_context_focus(
        user_id_new,"*",top_keys
    )

    if not success:
        logger.warning("PUT focus failed for user=%s",user_id)

    selected_traits = {
        k: full_trait_map[k] for k in top_keys
    }

    result = {
        "selectedTraits": selected_traits,
        "reasoning": ranking.reasoning,
        "traitInsights": {
            k: ranking.traitInsights.get(k, "")
            for k in top_keys
        },
        "kpiResults": kpi_results,
        "isPartialProfile": is_partial_profile,
        "putSuccess": success,
    }

    user = await asyncio.get_event_loop().run_in_executor(None,get_user_by_identifier,user_id)
    if user:
        print("user Found")
        # await save_trait_focus_analysis( user=user,agent_name="trait_focus",result=result)
        await update_user_profile_trait_focus(user=user,trait_keys=top_keys)

    logger.info(
        "trait_focus completed: user=%s selected=%s partial=%s kpi=%s put_success=%s",
        user_id,
        top_keys,
        is_partial_profile,
        kpi_results is not None,
        success,
    )

    await save_recommendation(
        user=user,
        session=None, 
        rec_type="trait_focus",
        input_data={
            "profiling_json": profiling_json,
            "full_trait_map": full_trait_map,
            "kpiResults": kpi_results,
            "context": context,
        },
        output_data={
            "ranking": ranking.dict() if ranking else None
        },
        selected_items=top_keys,
        reasoning=ranking.reasoning if ranking else "",
        insights={
            k: ranking.traitInsights.get(k, "")
            for k in top_keys
        } if ranking else {},

        applied=success,
        applied_changes={
            "UserProfile.trait_focus": top_keys if success else []
        },
        meta={
            "model": "llm_trait_focus",
            "success": success
        }
    )

    return result