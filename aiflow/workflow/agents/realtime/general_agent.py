# agents/general_agent.py
from agents.realtime import RealtimeAgent

from aiflow.workflow.tools.end_tools import end_session
from aiflow.workflow.tools.guardrails_tool import get_best_guardrail, apply_guardrail
from aiflow.workflow.tools.kpi_feedback_tool import record_kpi_feedback
from aiflow.workflow.tools.user_data_tool import (
    ENABLE_SMARTEVENT,
    add_user_data,
    get_user_data,
    record_user_data_feedback,
    update_user_data,
)

from aiflow.workflow.tools.search_tool import search_conversation_memory
from aiflow.workflow.tools.game_tools import fetch_game, submit_game
from aiflow.workflow.tools.assessment_tools import fetch_topic, submit_answer

from aiflow.workflow.preferences import split_entities, render_speaking
# The prompt text comes from the version PROMPT_VERSION selects (v1 = the
# frozen old prompt, v2 = the live one); see aiflow/workflow/prompts/version.py.
from aiflow.workflow.prompts.version import PROMPT_PACKAGES, PROMPT_VERSION, prompt_module
from types import SimpleNamespace

from aiflow.workflow.prompts.enneagram_hypotheses import render_enneagram_hypotheses
from aiflow.workflow.prompts.measured_profile import render_insight_guidance, render_measured_profile
from aiflow.workflow.prompts.realtime.user_model import MAX_LINES_PER_SECTION
from aiflow.core.managers.prompt_priority import (
    PROTECTED_PRIORITY,
    PriorityRules,
    annotate_priorities,
    entities_without,
    model_without,
    pinned_item_ids,
    prompt_units,
)

# Name in this module → (prompt module, name in it). A missing name loads as
# None (v1 has no plan formatter: it keeps the full records it was written for).
_PROMPT_PARTS = {
    "BASE": ("converstion", "BASE"),
    "RESUME_PROMPT": ("resume", "RESUME_PROMPT"),
    "KAION_MASTER": ("kaion", "KAION_MASTER"),
    "KAION_DESCRPTION": ("kaion", "KAION_DESCRPTION"),
    "ACTIVITY_PHASE": ("activity", "ACTIVITY_PHASE"),
    "build_welcome": ("welcome", "build_welcome"),
    "LANGUGE": ("language", "LANGUGE"),
    "RADICAL": ("radical", "RADICAL"),
    "GUARDRAILS": ("guardrails", "GUARDRAILS"),
    "KPS_MODE_PROMPT": ("kps", "KPS_MODE_PROMPT"),
    "KPS_END_PROMPT": ("kps", "KPS_END_PROMPT"),
    "SMART_EVEANT_PROMOT": ("smart_event", "SMART_EVEANT_PROMOT"),
    "SMART_EVENT_FOLLOW_UP": ("smart_event", "SMART_EVENT_FOLLOW_UP"),
    "SMART_EVENT_COMPACT": ("smart_event", "SMART_EVENT_COMPACT"),
    "SMART_EVENT_FOLLOW_UP_COMPACT": ("smart_event", "SMART_EVENT_FOLLOW_UP_COMPACT"),
    "FORMAT_EVENTS_FOR_PROMPT": ("smart_event", "format_events_for_prompt"),
    "NPS_KPI_SECTION": ("nps_kpi", "NPS_KPI_SECTION"),
    "NPS_NO_DATA_SECTION": ("nps_kpi", "NPS_NO_DATA_SECTION"),
    "build_trait_focus_prompt": ("trait_focus", "build_trait_focus_prompt"),
    "INITIAL_SYNTHESIS": ("user_model", "INITIAL_SYNTHESIS"),
    "USER_MODEL_RULES": ("user_model", "USER_MODEL_RULES"),
    "render_opening_decision": ("user_model", "render_opening_decision"),
    "append_opening_decision": ("user_model", "append_opening_decision"),
    "render_user_model": ("user_model", "render_user_model"),
}


def _load_prompt_set(version: str) -> SimpleNamespace:
    return SimpleNamespace(**{
        name: getattr(prompt_module(module, version), attr, None)
        for name, (module, attr) in _PROMPT_PARTS.items()
    })


# Both versions are loaded, so a session-start try can pick either one.
PROMPT_SETS = {version: _load_prompt_set(version) for version in PROMPT_PACKAGES}
_DEFAULT_PROMPTS = PROMPT_SETS[PROMPT_VERSION]

BASE = _DEFAULT_PROMPTS.BASE
RESUME_PROMPT = _DEFAULT_PROMPTS.RESUME_PROMPT
KAION_MASTER = _DEFAULT_PROMPTS.KAION_MASTER
KAION_DESCRPTION = _DEFAULT_PROMPTS.KAION_DESCRPTION
ACTIVITY_PHASE = _DEFAULT_PROMPTS.ACTIVITY_PHASE
build_welcome = _DEFAULT_PROMPTS.build_welcome
LANGUGE = _DEFAULT_PROMPTS.LANGUGE
RADICAL = _DEFAULT_PROMPTS.RADICAL
GUARDRAILS = _DEFAULT_PROMPTS.GUARDRAILS
KPS_MODE_PROMPT = _DEFAULT_PROMPTS.KPS_MODE_PROMPT
KPS_END_PROMPT = _DEFAULT_PROMPTS.KPS_END_PROMPT
SMART_EVEANT_PROMOT = _DEFAULT_PROMPTS.SMART_EVEANT_PROMOT
SMART_EVENT_FOLLOW_UP = _DEFAULT_PROMPTS.SMART_EVENT_FOLLOW_UP
SMART_EVENT_COMPACT = _DEFAULT_PROMPTS.SMART_EVENT_COMPACT
SMART_EVENT_FOLLOW_UP_COMPACT = _DEFAULT_PROMPTS.SMART_EVENT_FOLLOW_UP_COMPACT
FORMAT_EVENTS_FOR_PROMPT = _DEFAULT_PROMPTS.FORMAT_EVENTS_FOR_PROMPT
NPS_KPI_SECTION = _DEFAULT_PROMPTS.NPS_KPI_SECTION
NPS_NO_DATA_SECTION = _DEFAULT_PROMPTS.NPS_NO_DATA_SECTION
build_trait_focus_prompt = _DEFAULT_PROMPTS.build_trait_focus_prompt
INITIAL_SYNTHESIS = _DEFAULT_PROMPTS.INITIAL_SYNTHESIS
USER_MODEL_RULES = _DEFAULT_PROMPTS.USER_MODEL_RULES
render_opening_decision = _DEFAULT_PROMPTS.render_opening_decision
render_user_model = _DEFAULT_PROMPTS.render_user_model
# from aiflow.workflow.prompts.realtime.layer import (
#     LAYER_ENGAGEMENT_PROMPT,
#     format_layer_data,
# )

from django.utils import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from datetime import datetime

import json
import logging
import os
import re

import tiktoken

MAX_PROMPT_TOKENS = int(os.getenv("MAX_PROMPT_TOKENS", "16000"))
# Not enforced by the provider at session.update: check_prompt_limits saw
# 64,000-token instructions accepted on Azure and OpenAI (11 Nov 2026). It is
# kept as the prompt budget so the conversation keeps room in the model's
# context (32,000 tokens on gpt-realtime-1.5, 128,000 on gpt-realtime-2).
PROVIDER_INSTRUCTIONS_TOKEN_LIMIT = 16384
# Our tokenizer is an estimate of the provider's count.
PROMPT_TOKEN_SAFETY_MARGIN = 200
logger = logging.getLogger(__name__)
logger.info("Realtime session prompt version: %s", PROMPT_VERSION)
TOKEN_ENCODER = tiktoken.get_encoding("o200k_base")
STATIC_PROMPT_SOURCES = tuple(
    source
    for prompts in PROMPT_SETS.values()
    for source in (
        prompts.BASE, prompts.KAION_DESCRPTION, prompts.KAION_MASTER, prompts.ACTIVITY_PHASE,
        prompts.LANGUGE, prompts.RADICAL, prompts.GUARDRAILS, prompts.SMART_EVEANT_PROMOT,
        prompts.SMART_EVENT_FOLLOW_UP, prompts.NPS_KPI_SECTION, prompts.NPS_NO_DATA_SECTION,
        prompts.RESUME_PROMPT, prompts.USER_MODEL_RULES, prompts.INITIAL_SYNTHESIS,
    )
    if source
)
STATIC_PROMPT_HEADINGS = {
    match.group(1).strip()
    for source in STATIC_PROMPT_SOURCES
    for match in re.finditer(r"(?m)^# (?![=])(.+)$", source)
}


def _describe_gap(delta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 0:
        return "just now"
    if minutes < 2:
        return "moments ago (less than 2 minutes)"
    if minutes < 60:
        return f"{minutes} minutes ago"
    hours = minutes // 60
    if hours < 24:
        return "about an hour ago" if hours == 1 else f"about {hours} hours ago"
    days = hours // 24
    if days == 1:
        return "about a day ago"
    if days < 7:
        return f"{days} days ago"
    weeks = days // 7
    if days < 30:
        return "about a week ago" if weeks == 1 else f"about {weeks} weeks ago"
    months = days // 30
    if days < 365:
        return "about a month ago" if months == 1 else f"about {months} months ago"
    return "more than a year ago"


def _format_previous_session(previous_session_at, user_tz):
    """Return (local ISO timestamp, elapsed-gap phrase) for the previous session.

    The DB layer hands this over as a UTC ISO string while the rest of the time
    block is in the user's zone, so convert it here and state the gap in words
    rather than leaving the agent to subtract two different clocks.
    """
    if not previous_session_at:
        return None, None

    value = previous_session_at
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            logger.warning(
                "Unparseable previous_session_at (%r); passing it through unconverted",
                previous_session_at,
            )
            return previous_session_at, None

    if timezone.is_naive(value):
        value = value.replace(tzinfo=ZoneInfo("UTC"))

    return value.astimezone(user_tz).isoformat(), _describe_gap(timezone.now() - value)


def _serialize_for_token_count(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def _count_tokens(text: str) -> int:
    return len(TOKEN_ENCODER.encode(text))


class PromptTooLongError(Exception):
    """The core prompt alone does not fit the provider's instructions limit."""


def _prompt_token_limit() -> int:
    """Token budget for the prompt. Reserves room for the larger KPS block
    (the screen's, or the one-reply block after leaving it), which is added
    later without re-checking the size. Games add nothing to the prompt."""
    screen_blocks = [block for block in (KPS_MODE_PROMPT, KPS_END_PROMPT) if block]
    hard_limit = (
        PROVIDER_INSTRUCTIONS_TOKEN_LIMIT
        - PROMPT_TOKEN_SAFETY_MARGIN
        - max((_count_tokens(block + "\n\n") for block in screen_blocks), default=0)
    )
    return min(MAX_PROMPT_TOKENS, hard_limit) if MAX_PROMPT_TOKENS > 0 else hard_limit


def _log_agent_input_token_breakdown(agent_input: dict) -> None:
    if not logger.isEnabledFor(logging.INFO):
        return

    serialized_input = _serialize_for_token_count(agent_input)
    field_counts = {
        key: len(TOKEN_ENCODER.encode(_serialize_for_token_count(value)))
        for key, value in agent_input.items()
    }
    logger.info(
        "GeneralAgent input token breakdown (tokenizer=o200k_base serialized_input_tokens=%s "
        "fields=%s)",
        len(TOKEN_ENCODER.encode(serialized_input)),
        json.dumps(field_counts, ensure_ascii=False, sort_keys=True),
    )


def _log_prompt_token_breakdown(prompt: str, session_id: str) -> None:
    if not logger.isEnabledFor(logging.INFO):
        return

    sections = []
    matches = list(re.finditer(r"(?m)^# (?![=])(.+)$", prompt))
    for index, match in enumerate(matches):
        section_end = matches[index + 1].start() if index + 1 < len(matches) else len(prompt)
        section_text = prompt[match.start():section_end]
        sections.append({
            "section": (
                match.group(1).strip()
                if match.group(1).strip() in STATIC_PROMPT_HEADINGS
                else "dynamic_or_unlabeled"
            ),
            "tokens": len(TOKEN_ENCODER.encode(section_text)),
        })

    logger.info(
        "GeneralAgent final prompt token breakdown (session_id=%s tokenizer=o200k_base "
        "prompt_tokens_estimate=%s prompt_chars=%s sections=%s)",
        session_id,
        len(TOKEN_ENCODER.encode(prompt)),
        len(prompt),
        json.dumps(sections, ensure_ascii=False),
    )


def build_resume_block(current_session_history, resume_prompt=None) -> str:
    if not current_session_history:
        return ""

    conversation_lines = []
    for msg in current_session_history:
        user_text = (msg.get("user_text") or "").strip()
        assistant_text = (msg.get("assistant_text") or "").strip()
        if user_text:
            conversation_lines.append(f"User: {user_text}")
        if assistant_text:
            conversation_lines.append(f"Assistant: {assistant_text}")

    conversation_text = "\n".join(conversation_lines)
    if not conversation_text:
        return ""

    return (resume_prompt or RESUME_PROMPT).format(conversation_history=conversation_text)


def format_entities(entities) -> str:
    """Render stored user facts as short readable lines for the prompt."""
    if not entities or not isinstance(entities, dict):
        return "(nothing known yet)"
    facts, _ = split_entities(entities)
    if not facts or not isinstance(facts, dict):
        return "(nothing known yet)"
    lines = []
    for key, value in facts.items():
        if key in ("speaking", "response_style"):
            continue
        if value in (None, "", [], {}):
            continue
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(v) for v in value)
        elif isinstance(value, dict):
            value = ", ".join(
                f"{k}: {v}" for k, v in value.items()
                if k not in ("speaking", "response_style")
            )
            if not value:
                continue
        lines.append(f"- {key}: {value}")
    return "\n".join(lines) if lines else "(nothing known yet)"


def format_session_topics(previous_session_analysis) -> str:
    if not previous_session_analysis:
        return "(no earlier sessions analysed yet)"

    from aiflow.taxonomy.topic_memory import (
        format_topic_pattern_lines,
        is_topic_pattern_payload,
        render_recurring_themes,
    )

    if is_topic_pattern_payload(previous_session_analysis):
        return render_recurring_themes(
            format_topic_pattern_lines(previous_session_analysis)
        )

    return _format_legacy_session_topics(previous_session_analysis)


def _format_legacy_session_topics(previous_session_analysis) -> str:
    from aiflow.taxonomy.topic_memory import render_recurring_themes

    try:
        from aiflow.taxonomy import get_taxonomy
        taxonomy = get_taxonomy()
    except Exception:
        taxonomy = None

    def topic_label(tid):
        if taxonomy is not None:
            topic = taxonomy.topic(tid)
            if topic is not None:
                return topic.label
            if tid == getattr(taxonomy, "miscellaneous_id", None):
                return taxonomy.miscellaneous_label
        return str(tid).replace("_", " ")

    from collections import Counter

    counts = Counter()
    for row in previous_session_analysis:
        seen = set()
        for topic in row.get("topics", []):
            tid = topic.get("id") if isinstance(topic, dict) else topic
            if not tid or tid in seen:
                continue
            seen.add(tid)
            counts[tid] += 1

    if not counts:
        return "(no recurring themes yet)"

    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], topic_label(kv[0])))
    parts = []
    for tid, n in ordered:
        label = topic_label(tid)
        parts.append(f"{label} ({n} sessions)" if n > 1 else label)

    return render_recurring_themes(parts)


# Recurring-themes section wrapper. build_prompt fills {RECURRING_TOPICS} and
# omits the whole section when there are no recurring themes.
RECURRING_SECTION = """# RECURRING THEMES & INTERESTS (from earlier sessions)
{RECURRING_TOPICS}
Use these to pick up threads, steer gently toward what matters to the user, and show continuity ("we keep coming back to…"). They are interests, not obligations — do not force them, do not recite them as a list, and let the user lead."""


def _new_reduction_report(token_limit: int, initial_tokens: int) -> dict:
    """What one prompt build cut to fit the token limit.

    removed_data lists the prompt_data fields that were cut or shortened, in
    the order they were cut; steps has one entry per reduction with the
    tokens before/after and, for lists, how many items were kept.
    """
    return {
        "reduced": False,
        "failed": False,
        "token_limit": token_limit,
        "initial_tokens": initial_tokens,
        "final_tokens": initial_tokens,
        "removed_tokens": 0,
        "removed_data": [],
        "steps": [],
    }


_DEFAULT_FORMATTER = object()


def _events_for_prompt(events, *, empty, formatter=_DEFAULT_FORMATTER):
    """The plans as the prompt shows them: one line each in v2, the full
    records unchanged in v1. `empty` is used in v2 when there are none."""
    if formatter is _DEFAULT_FORMATTER:
        formatter = FORMAT_EVENTS_FOR_PROMPT
    if formatter is None:
        return events
    return formatter(events) or empty


def _build_prompt(user_id: str, session_id: str, last_summary: str = "", other_summaries: str = "",
                  new_user: str = "false", user_full_name: str = "", trait_focus_data: dict | None = None,
                  smart_events=None, welcome_history=None, created_at=None, current_session_history=None,
                  skip_welcome=False, user_entities=None, user_kpi: str = "", previous_session_analysis=None,
                  guardrail_taxonomy="", user_timezone: str = "UTC", layer_data=None,
                  current_time_context=None, previous_session_at=None,
                  session_context=None, reduction_report: dict | None = None,
                  prompt_version: str | None = None, trim: bool = True,
                  ) -> str:
    """reduction_report, when given, is filled in place with what was cut to
    fit the token limit (see _new_reduction_report), even when the build
    fails with PromptTooLongError.

    prompt_version picks the prompt text (v1 or v2; default PROMPT_VERSION).
    trim=False returns the whole prompt with nothing cut, whatever its size
    (a session-start try that lets the provider decide)."""
    P = PROMPT_SETS[prompt_version or PROMPT_VERSION]
    session_context = session_context or {}
    try:
        user_tz = ZoneInfo(user_timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        user_tz = ZoneInfo("UTC")
    if (
        isinstance(current_time_context, dict)
        and current_time_context.get("local_datetime")
        and current_time_context.get("timezone") == str(user_tz)
    ):
        current_datetime = current_time_context["local_datetime"]
    else:
        current_datetime = timezone.now().astimezone(user_tz).isoformat()
    current_timezone = str(user_tz)
    previous_session_local, previous_session_gap = _format_previous_session(
        previous_session_at, user_tz
    )

    # Every user-model item, entity fact and profile block has a priority
    # (prompt_priority); over the token limit the lowest ones go first.
    user_model_data = session_context.get("model")
    pinned = pinned_item_ids(session_context.get("opening"))
    rules = PriorityRules(session_context.get("priority_rules"))
    annotate_priorities(user_model_data, pinned, rules)
    rendered_blocks = {
        "measured_profile": render_measured_profile(session_context.get("profile")),
        "enneagram": render_enneagram_hypotheses(session_context.get("enneagram")),
        "insight_guidance": render_insight_guidance(
            session_context.get("insight"),
            offer_pending=bool(session_context.get("offer_initial_synthesis")),
        ),
    }

    def render_user_model_text(dropped) -> str:
        return "\n\n".join(
            block for block in (
                P.render_user_model(model_without(user_model_data, dropped)),
                *(text for name, text in rendered_blocks.items() if f"block:{name}" not in dropped),
            ) if block
        )

    priority_units = prompt_units(
        user_model_data,
        split_entities(user_entities)[0] if isinstance(user_entities, dict) else {},
        rules=rules,
        pinned=pinned,
        blocks=[name for name, text in rendered_blocks.items() if text],
        max_per_bucket=MAX_LINES_PER_SECTION,
    )
    current_time_block = (
        f"LOCAL DATETIME: {current_datetime}\n"
        f"TIMEZONE: {current_timezone}\n"
        f"PREVIOUS SESSION STARTED: {previous_session_local or 'unknown'}\n"
        f"TIME SINCE PREVIOUS SESSION: {previous_session_gap or 'unknown'}"
    )

    prompt_data = {
        "last_summary": last_summary,
        "other_summaries": other_summaries,
        "welcome_history": welcome_history,
        "current_session_history": current_session_history,
        "previous_session_analysis": previous_session_analysis,
        "trait_focus_data": trait_focus_data,
        "smart_events": smart_events,
        "user_kpi": user_kpi,
        "user_model": render_user_model_text(frozenset()),
        "user_entities": user_entities,
        "initial_synthesis": P.INITIAL_SYNTHESIS if session_context.get("offer_initial_synthesis") else "",
        # The rules describe tools that are only registered behind this flag.
        # "full" → "compact" → False as the prompt is reduced to fit.
        "smart_event_rules": "full" if ENABLE_SMARTEVENT else False,
        "activity_phase": P.ACTIVITY_PHASE,
    }
    opening_decision = (
        "" if skip_welcome or str(new_user).lower() == "true"
        else P.render_opening_decision(session_context.get("opening"))
    )

    def render_prompt() -> str:
        welcome = "" if skip_welcome else P.build_welcome(
            new_user=new_user,
            last_summary=prompt_data["last_summary"],
            other_summaries=prompt_data["other_summaries"],
            user_full_name=user_full_name,
            welcome_history=prompt_data["welcome_history"],
            created_at=created_at,
            # USER UPCOMING EVENTS already lists them when the smart event
            # rules are in the prompt; the welcome gets them only otherwise.
            smart_events="" if prompt_data["smart_event_rules"] else _events_for_prompt(
                prompt_data["smart_events"], empty="", formatter=P.FORMAT_EVENTS_FOR_PROMPT,
            ),
            current_datetime=current_datetime,
            current_timezone=current_timezone,
            previous_session_at=previous_session_local,
            previous_session_gap=previous_session_gap,
        )
        resume_block = (
            build_resume_block(prompt_data["current_session_history"], P.RESUME_PROMPT)
            if skip_welcome else ""
        )

        has_kpi = (
            bool(prompt_data["user_kpi"])
            and prompt_data["user_kpi"].strip() != "(no neuroplasticity data yet)"
        )
        kpi_section = (
            P.NPS_KPI_SECTION.replace("{KPI_NPS}", prompt_data["user_kpi"])
            if has_kpi else P.NPS_NO_DATA_SECTION
        )

        topics_line = format_session_topics(prompt_data["previous_session_analysis"])
        has_topics = bool(topics_line) and not topics_line.startswith("(no ")
        recurring_section = (
            RECURRING_SECTION.replace("{RECURRING_TOPICS}", topics_line)
            if has_topics else ""
        )
        smart_event_block = smart_event_follow_block = ""
        if prompt_data["smart_event_rules"]:
            compact = prompt_data["smart_event_rules"] == "compact"
            rules_template = P.SMART_EVENT_COMPACT if compact else P.SMART_EVEANT_PROMOT
            follow_template = P.SMART_EVENT_FOLLOW_UP_COMPACT if compact else P.SMART_EVENT_FOLLOW_UP
            smart_event_block = rules_template.format(
                current_datetime=current_datetime,
                current_timezone=current_timezone,
            )
            smart_event_follow_block = follow_template.format(
                smart_events=_events_for_prompt(
                    prompt_data["smart_events"], empty="(none)", formatter=P.FORMAT_EVENTS_FOR_PROMPT,
                ) or [],
                current_datetime=current_datetime,
                current_timezone=current_timezone,
            )

        prompt = P.BASE.format(
            CURRENT_TIME_CONTEXT=current_time_block,
            user_id=user_id,
            session_id=session_id,
            KAION_DESCRPTION=P.KAION_DESCRPTION,
            USER_ENTITIES=format_entities(prompt_data["user_entities"]),
            USER_MODEL=prompt_data["user_model"],
            INITIAL_SYNTHESIS=prompt_data["initial_synthesis"],
            SPEAKING_PREFERENCE=render_speaking(user_entities or {}),
            KPI_SECTION=kpi_section,
            RECURRING_SECTION=recurring_section,
            WELCOME=welcome,
            ACTIVITY_PHASE=prompt_data["activity_phase"],
            GUARDRAILS=P.GUARDRAILS.format(
                GUARDRAIL_TAXONOMY=guardrail_taxonomy or "(no active guardrail categories)"
            ),
            LANGUGE=P.LANGUGE,
            KAION_MASTER=P.KAION_MASTER,
            RADICAL=P.RADICAL,
            TRAIT_FOCUS=prompt_data["trait_focus_data"],
            SMART_EVEANT_PROMOT=smart_event_block,
            SMART_EVENT_FOLLOW_UP=smart_event_follow_block,
            RESUME_BLOCK=resume_block,
        )
        return P.append_opening_decision(prompt, opening_decision)

    token_limit = _prompt_token_limit()
    prompt = render_prompt()
    prompt_tokens = initial_tokens = _count_tokens(prompt)

    report = reduction_report if reduction_report is not None else {}
    report.clear()
    report.update(_new_reduction_report(token_limit, initial_tokens))
    report.update(prompt_version=prompt_version or PROMPT_VERSION, trimmed=trim)
    if prompt_tokens <= token_limit or not trim:
        return prompt

    def apply_reduction(field: str, value, reason: str) -> bool:
        nonlocal prompt, prompt_tokens
        if prompt_data[field] == value:
            return prompt_tokens <= token_limit
        before_value = prompt_data[field]
        tokens_before = prompt_tokens
        prompt_data[field] = value
        prompt = render_prompt()
        prompt_tokens = _count_tokens(prompt)

        step = {
            "reason": reason,
            "data": field,
            "tokens_before": tokens_before,
            "tokens_after": prompt_tokens,
            "removed_tokens": tokens_before - prompt_tokens,
        }
        if isinstance(before_value, (list, tuple)):
            step["items_before"] = len(before_value)
            step["items_after"] = len(value) if isinstance(value, (list, tuple)) else 0
        report["steps"].append(step)
        if field not in report["removed_data"]:
            report["removed_data"].append(field)
        report.update(
            reduced=True,
            final_tokens=prompt_tokens,
            removed_tokens=initial_tokens - prompt_tokens,
        )

        logger.warning(
            "GeneralAgent prompt reduced (session_id=%s reason=%s tokens=%s limit=%s)",
            session_id,
            reason,
            prompt_tokens,
            token_limit,
        )
        return prompt_tokens <= token_limit

    dropped_units = set()

    def trim_by_priority(candidates, reason: str) -> bool:
        """Drops the fewest of `candidates` (lowest priority first) that makes
        the prompt fit, or all of them. User model and entities are cut
        together, in one priority order."""
        nonlocal prompt, prompt_tokens
        candidates = [unit for unit in candidates if unit.id not in dropped_units]
        if not candidates:
            return prompt_tokens <= token_limit
        tokens_before = prompt_tokens

        def render_without(count):
            dropped = frozenset(dropped_units | {unit.id for unit in candidates[:count]})
            prompt_data["user_model"] = render_user_model_text(dropped)
            prompt_data["user_entities"] = entities_without(user_entities, dropped)
            text = render_prompt()
            return text, _count_tokens(text)

        # Fewer dropped never means fewer tokens, so the smallest count that
        # fits is found by bisection (a few renders, not one per item).
        text, tokens = render_without(len(candidates))
        count = len(candidates)
        if tokens <= token_limit:
            low, high = 1, len(candidates)
            while low < high:
                middle = (low + high) // 2
                if render_without(middle)[1] <= token_limit:
                    high = middle
                else:
                    low = middle + 1
            count = low
            text, tokens = render_without(count)
        removed = candidates[:count]
        dropped_units.update(unit.id for unit in removed)
        prompt, prompt_tokens = text, tokens

        report["steps"].append({
            "reason": reason,
            "data": "user_model",
            "tokens_before": tokens_before,
            "tokens_after": prompt_tokens,
            "removed_tokens": tokens_before - prompt_tokens,
            "items_before": len(candidates),
            "items_after": len(candidates) - count,
            "max_removed_priority": max(unit.priority for unit in removed),
            "removed": [
                {"unit": unit.id, "label": unit.label, "priority": unit.priority}
                for unit in removed[:50]
            ],
        })
        for field, kind in (("user_model", ("item", "block")), ("user_entities", ("entity",))):
            if any(unit.kind in kind for unit in removed) and field not in report["removed_data"]:
                report["removed_data"].append(field)
        report.update(
            reduced=True,
            final_tokens=prompt_tokens,
            removed_tokens=initial_tokens - prompt_tokens,
        )
        logger.warning(
            "GeneralAgent prompt reduced (session_id=%s reason=%s units=%s/%s max_priority=%s tokens=%s limit=%s)",
            session_id, reason, count, len(candidates),
            max(unit.priority for unit in removed), prompt_tokens, token_limit,
        )
        return prompt_tokens <= token_limit

    # What a typical session needs least goes first; the user's own data
    # (plans, user model, facts) goes last. Guardrails, the conversation flow,
    # persona and tone are never dropped.
    first_reductions = (
        ("other_summaries", "", "drop_older_summaries"),
        ("welcome_history", "", "drop_previous_welcome_messages"),
        ("previous_session_analysis", None, "drop_recurring_themes"),
        ("trait_focus_data", "", "drop_trait_context"),
        ("activity_phase", "", "drop_activity_phase"),
        ("user_kpi", "", "drop_kpi_context"),
        ("initial_synthesis", "", "drop_initial_synthesis"),
        # Without any rules, plans the user mentions are never saved, so the
        # short form is tried long before they are dropped.
        ("smart_event_rules", "compact", "compact_smart_event_rules"),
    )
    for field, value, reason in first_reductions:
        if reason == "compact_smart_event_rules" and prompt_data[field] != "full":
            continue  # never switch rules on when the feature is off
        if apply_reduction(field, value, reason):
            return prompt

    # The list holds the active plans first, closest first, then the closed
    # ones, so cutting from the end keeps the plans that matter now.
    events = prompt_data["smart_events"]
    if isinstance(events, (list, tuple)) and events:
        for keep_count in (3, 1, 0):
            if apply_reduction(
                "smart_events",
                list(events[:keep_count]),
                f"keep_{keep_count}_smart_events",
            ):
                return prompt
    elif events and apply_reduction("smart_events", [], "drop_smart_events"):
        return prompt

    # User model items, entity facts and profile blocks below
    # PROTECTED_PRIORITY, the lowest first and only as many as needed.
    if trim_by_priority(
        [unit for unit in priority_units if unit.priority < PROTECTED_PRIORITY],
        f"trim_by_priority_below_{PROTECTED_PRIORITY}",
    ):
        return prompt

    history = prompt_data["current_session_history"]
    if isinstance(history, (list, tuple)) and history:
        for keep_count in (8, 4, 2, 1, 0):
            if apply_reduction(
                "current_session_history",
                list(history[-keep_count:]) if keep_count else [],
                f"keep_{keep_count}_recent_messages",
            ):
                return prompt

    last_resort_reductions = (
        ("smart_event_rules", False, "drop_smart_event_rules"),
        ("last_summary", "", "drop_last_summary"),
    )
    for field, value, reason in last_resort_reductions:
        if apply_reduction(field, value, reason):
            return prompt

    # Last resort: the protected units too (goals, the opening thread, fixed facts).
    if trim_by_priority(priority_units, "trim_by_priority_all"):
        return prompt

    final_tokens = prompt_tokens
    report["failed"] = True
    logger.error(
        "GeneralAgent core prompt does not fit the limit "
        "(session_id=%s initial_tokens=%s final_tokens=%s limit=%s)",
        session_id,
        initial_tokens,
        final_tokens,
        token_limit,
    )
    # The provider would reject it and leave the session without these
    # instructions, guardrails included. Failing session start is safer.
    raise PromptTooLongError(
        f"Prompt is {final_tokens} tokens after all reductions (limit {token_limit})"
    )


def build_prompt(*args, modality: str = "voice", **kwargs) -> str:
    """GeneralAgent system prompt. modality="text" adapts it for text chat."""
    prompt = _build_prompt(*args, **kwargs)
    return  prompt


def general_agent_tools() -> list:
    """The tools KAION has in a voice session (also measured by
    check_prompt_limits, since their descriptions are sent to the provider)."""
    return [end_session, get_best_guardrail, apply_guardrail,
            search_conversation_memory, fetch_game, submit_game,
            fetch_topic, submit_answer, record_kpi_feedback,
            get_user_data, add_user_data, update_user_data,
            record_user_data_feedback]


class GeneralAgent(RealtimeAgent):
    def __init__(self, agent_input: dict):
        self.agent_input = agent_input
        _log_agent_input_token_breakdown(agent_input)
        self.user_id = str(agent_input["user_id"])
        self.session_id = agent_input["session_key"]
        self.other_summaries = agent_input["other_summaries"]
        self.last_summary = agent_input["last_summary"]
        self.user_full_name = agent_input["user_full_name"]
        self.agent_type = agent_input.get("agent_type", "GeneralAgent")
        self.user_entities = agent_input["user_entities"]
        self.user_kpi = agent_input["user_kpi"]
        trait_focus_data = agent_input.get("trait_focus_data") or {}
        full_trait_map = trait_focus_data.get("full_trait_map") or {}
        self.trait_focus_data = build_trait_focus_prompt(full_trait_map) if full_trait_map else ""
        self.smart_events = agent_input["smart_events"]
        self.welcome_history = agent_input["welcome_history"]
        self.created_at = agent_input.get("created_at")
        self.current_session_history = agent_input["current_session_history"]
        self.previous_session_analysis = agent_input["previous_session_analysis"]
        self.guardrail_taxonomy = agent_input["guardrail_taxonomy"]
        self.user_timezone = agent_input["user_timezone"]
        self.current_time_context = agent_input.get("current_time_context")
        self.previous_session_at = agent_input.get("previous_session_at")
        self.modality = agent_input.get("modality", "voice")
        self.session_context = agent_input.get("session_context") or {}
        # Filled by build_prompt with what was cut to fit the token limit.
        # Shared through agent_input so the session manager can store it even
        # when building fails and get_starting_agent returns None.
        self.prompt_reduction = {}
        agent_input["prompt_reduction"] = self.prompt_reduction
        # Set by the session manager for each session-start try (prompt_fallback):
        # which prompt version, and whether the data may be trimmed.
        attempt = agent_input.get("prompt_attempt") or {}
        self.prompt_version = attempt.get("version")
        self.trim_prompt = attempt.get("trim", True)

        self.additional_tools = general_agent_tools()

        super().__init__(name="GeneralAgent", tools=self.additional_tools)

        # Each branch sets self.instructions; building is expensive, so only once.
        if agent_input["new_user"]:
            self.set_signup()
        elif agent_input["new_session"]:
            self.set_login(self.last_summary, self.other_summaries)
        else:
            self.set_resume(self.current_session_history or [])

        _log_prompt_token_breakdown(self.instructions, self.session_id)

    def set_signup(self):
        self.instructions = build_prompt(
            self.user_id, self.session_id,
            last_summary="", other_summaries="", new_user="true", user_full_name=self.user_full_name,
            trait_focus_data=self.trait_focus_data,
            smart_events=self.smart_events,
            welcome_history=self.welcome_history,
            created_at=self.created_at,
            user_entities=self.user_entities,
            user_kpi=self.user_kpi,
            previous_session_analysis=self.previous_session_analysis,
            guardrail_taxonomy=self.guardrail_taxonomy,
            user_timezone=self.user_timezone,
            current_time_context=self.current_time_context,
            previous_session_at=self.previous_session_at,
            layer_data=self.agent_input,
            modality=self.modality,
            session_context=self.session_context,
            reduction_report=self.prompt_reduction,
            prompt_version=self.prompt_version,
            trim=self.trim_prompt,
        )

    def set_login(self, last_summary, other_summaries):
        self.instructions = build_prompt(
            self.user_id,
            self.session_id,
            last_summary,
            other_summaries,
            new_user="false",
            user_full_name=self.user_full_name,
            trait_focus_data=self.trait_focus_data,
            smart_events=self.smart_events,
            welcome_history=self.welcome_history,
            created_at=self.created_at,
            user_entities=self.user_entities,
            user_kpi=self.user_kpi,
            previous_session_analysis=self.previous_session_analysis,
            guardrail_taxonomy=self.guardrail_taxonomy,
            user_timezone=self.user_timezone,
            current_time_context=self.current_time_context,
            previous_session_at=self.previous_session_at,
            layer_data=self.agent_input,
            modality=self.modality,
            session_context=self.session_context,
            reduction_report=self.prompt_reduction,
            prompt_version=self.prompt_version,
            trim=self.trim_prompt,
        )

    def set_resume(self, current_session_history=None):
        history = current_session_history if current_session_history is not None else self.current_session_history

        self.instructions = build_prompt(
            self.user_id, self.session_id,
            last_summary=self.last_summary,
            other_summaries=self.other_summaries,
            new_user="false",
            user_full_name=self.user_full_name,
            trait_focus_data=self.trait_focus_data,
            smart_events=self.smart_events,
            welcome_history=self.welcome_history,
            created_at=self.created_at,
            current_session_history=history,
            skip_welcome=True,
            user_entities=self.user_entities,
            user_kpi=self.user_kpi,
            previous_session_analysis=self.previous_session_analysis,
            guardrail_taxonomy=self.guardrail_taxonomy,
            user_timezone=self.user_timezone,
            current_time_context=self.current_time_context,
            previous_session_at=self.previous_session_at,
            layer_data=self.agent_input,
            modality=self.modality,
            session_context=self.session_context,
            reduction_report=self.prompt_reduction,
            prompt_version=self.prompt_version,
            trim=self.trim_prompt,
        )