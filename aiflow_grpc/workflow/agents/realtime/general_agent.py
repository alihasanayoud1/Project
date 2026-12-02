# agents/general_agent.py
from agents.realtime import RealtimeAgent

from aiflow.workflow.tools.end_tools import end_session
from aiflow.workflow.tools.guardrails_tool import get_best_guardrail, apply_guardrail
from aiflow.workflow.tools.kpi_feedback_tool import record_kpi_feedback
from aiflow.workflow.tools.user_data_tool import (
    add_user_data,
    get_user_data,
    record_user_data_feedback,
    update_user_data,
)

from aiflow.workflow.tools.search_tool import search_conversation_memory, search_knowledge_base
from aiflow.workflow.tools.game_tools import fetch_game, submit_game
from aiflow.workflow.tools.assessment_tools import fetch_topic, submit_answer

from aiflow.workflow.preferences import split_entities, render_speaking
from aiflow.workflow.prompts.realtime.converstion import BASE
from aiflow.workflow.prompts.realtime.resume import RESUME_PROMPT
from aiflow.workflow.prompts.realtime.kaion import KAION_MASTER, KAION_DESCRPTION
from aiflow.workflow.prompts.realtime.activity import ACTIVITY_PHASE
from aiflow.workflow.prompts.realtime.welcome import build_welcome
from aiflow.workflow.prompts.realtime.language import LANGUGE
from aiflow.workflow.prompts.realtime.radical import RADICAL
from aiflow.workflow.prompts.realtime.guardrails import GUARDRAILS
from aiflow.workflow.tools.smart_event_tool import (
    emit_smart_event,
    recall_related_events,
    update_smart_event_status,
)
from aiflow.workflow.prompts.realtime.smart_event import SMART_EVEANT_PROMOT
from aiflow.workflow.prompts.realtime.smart_event import SMART_EVENT_FOLLOW_UP
from aiflow.workflow.prompts.realtime.nps_kpi import NPS_KPI_SECTION
from aiflow.workflow.prompts.realtime.trait_focus import build_trait_focus_prompt
from aiflow.workflow.prompts.realtime.text_channel import apply_text_modality
from aiflow.workflow.prompts.enneagram_hypotheses import render_enneagram_hypotheses
from aiflow.workflow.prompts.measured_profile import render_insight_guidance, render_measured_profile
from aiflow.core.managers.prompt_priority import (
    PROTECTED_PRIORITY,
    PriorityRules,
    annotate_priorities,
    entities_without,
    model_without,
    pinned_item_ids,
    prompt_units,
)
from aiflow.workflow.prompts.realtime.user_model import (
    INITIAL_SYNTHESIS,
    USER_MODEL_RULES,
    MAX_LINES_PER_SECTION,
    append_opening_decision,
    render_opening_decision,
    render_user_model,
)
# from aiflow.workflow.prompts.realtime.layer import (
#     LAYER_ENGAGEMENT_PROMPT,
#     format_layer_data,
# )

from django.utils import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import json
import logging
import re

import tiktoken

ENABLE_SMARTEVENT = False
MAX_PROMPT_TOKENS = 16000
logger = logging.getLogger(__name__)
TOKEN_ENCODER = tiktoken.get_encoding("o200k_base")
STATIC_PROMPT_SOURCES = (
    BASE,
    KAION_DESCRPTION,
    KAION_MASTER,
    ACTIVITY_PHASE,
    LANGUGE,
    RADICAL,
    GUARDRAILS,
    SMART_EVEANT_PROMOT,
    SMART_EVENT_FOLLOW_UP,
    NPS_KPI_SECTION,
    RESUME_PROMPT,
    USER_MODEL_RULES,
    INITIAL_SYNTHESIS,
)
STATIC_PROMPT_HEADINGS = {
    match.group(1).strip()
    for source in STATIC_PROMPT_SOURCES
    for match in re.finditer(r"(?m)^# (?![=])(.+)$", source)
}


def _serialize_for_token_count(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def _count_tokens(text: str) -> int:
    return len(TOKEN_ENCODER.encode(text))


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


def build_resume_block(current_session_history) -> str:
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

    return RESUME_PROMPT.format(conversation_history=conversation_text)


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


def _build_prompt(user_id: str, session_id: str, last_summary: str = "", other_summaries: str = "",
                  new_user: str = "false", user_full_name: str = "", trait_focus_data: dict | None = None,
                  smart_events=None, welcome_history=None, created_at=None, current_session_history=None,
                  skip_welcome=False, user_entities=None, user_kpi: str = "", previous_session_analysis=None,
                  guardrail_taxonomy="", user_timezone: str = "UTC", layer_data=None,
                  current_time_context=None, previous_session_at=None,
                  session_context=None, reduction_report: dict | None = None,
                  modality: str = "voice",
                  ) -> str:
    """reduction_report, when given, is filled in place with what was cut to
    fit MAX_PROMPT_TOKENS (same shape as in aiflow, see record_prompt_reduction)."""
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
    current_time_block = (
        f"LOCAL DATETIME: {current_datetime}\n"
        f"TIMEZONE: {current_timezone}\n"
        f"PREVIOUS SESSION STARTED: {previous_session_at or 'unknown'}"
    )

    # Every user-model item, entity fact and profile block has a priority
    # (prompt_priority, UserDataDefinition); over the limit the lowest go first.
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
                render_user_model(model_without(user_model_data, dropped)),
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
    }
    opening_decision = (
        "" if skip_welcome or str(new_user).lower() == "true"
        else render_opening_decision(session_context.get("opening"))
    )
    initial_synthesis = INITIAL_SYNTHESIS if session_context.get("offer_initial_synthesis") else ""

    def render_prompt() -> str:
        welcome = "" if skip_welcome else build_welcome(
            new_user=new_user,
            last_summary=prompt_data["last_summary"],
            other_summaries=prompt_data["other_summaries"],
            user_full_name=user_full_name,
            welcome_history=prompt_data["welcome_history"],
            created_at=created_at,
            smart_events=prompt_data["smart_events"],
            current_datetime=current_datetime,
            current_timezone=current_timezone,
            previous_session_at=previous_session_at,
        )
        resume_block = (
            build_resume_block(prompt_data["current_session_history"])
            if skip_welcome else ""
        )

        has_kpi = (
            bool(prompt_data["user_kpi"])
            and prompt_data["user_kpi"].strip() != "(no neuroplasticity data yet)"
        )
        kpi_section = (
            NPS_KPI_SECTION.replace("{KPI_NPS}", prompt_data["user_kpi"])
            if has_kpi else ""
        )

        topics_line = format_session_topics(prompt_data["previous_session_analysis"])
        has_topics = bool(topics_line) and not topics_line.startswith("(no ")
        recurring_section = (
            RECURRING_SECTION.replace("{RECURRING_TOPICS}", topics_line)
            if has_topics else ""
        )
        smart_event_block = SMART_EVEANT_PROMOT.format(
            current_datetime=current_datetime,
            current_timezone=current_timezone,
        )
        smart_event_follow_block = SMART_EVENT_FOLLOW_UP.format(
            smart_events=prompt_data["smart_events"] or [],
            current_datetime=current_datetime,
            current_timezone=current_timezone,
        )

        text = BASE.format(
            CURRENT_TIME_CONTEXT=current_time_block,
            user_id=user_id,
            session_id=session_id,
            KAION_DESCRPTION=KAION_DESCRPTION,
            USER_ENTITIES=format_entities(prompt_data["user_entities"]),
            USER_MODEL=prompt_data["user_model"],
            INITIAL_SYNTHESIS=initial_synthesis,
            SPEAKING_PREFERENCE=render_speaking(user_entities or {}),
            KPI_SECTION=kpi_section,
            RECURRING_SECTION=recurring_section,
            WELCOME=welcome,
            ACTIVITY_PHASE=ACTIVITY_PHASE,
            GUARDRAILS=GUARDRAILS.format(
                GUARDRAIL_TAXONOMY=guardrail_taxonomy or "(no active guardrail categories)"
            ),
            LANGUGE=LANGUGE,
            KAION_MASTER=KAION_MASTER,
            RADICAL=RADICAL,
            TRAIT_FOCUS=prompt_data["trait_focus_data"],
            SMART_EVEANT_PROMOT=smart_event_block,
            SMART_EVENT_FOLLOW_UP=smart_event_follow_block,
            RESUME_BLOCK=resume_block,
        )
        # Text chat adapts the prompt here, so the token count (and every cut)
        # includes it and the final prompt stays within MAX_PROMPT_TOKENS.
        text = apply_text_modality(text) if modality == "text" else text
        return append_opening_decision(text, opening_decision)

    prompt = render_prompt()
    prompt_tokens = initial_tokens = _count_tokens(prompt)
    report = reduction_report if reduction_report is not None else {}
    report.clear()
    report.update({
        "reduced": False, "failed": False, "token_limit": MAX_PROMPT_TOKENS,
        "initial_tokens": initial_tokens, "final_tokens": initial_tokens,
        "removed_tokens": 0, "removed_data": [], "steps": [],
    })
    if MAX_PROMPT_TOKENS <= 0 or prompt_tokens <= MAX_PROMPT_TOKENS:
        return prompt

    def record_step(step, fields):
        report["steps"].append(step)
        for field in fields:
            if field not in report["removed_data"]:
                report["removed_data"].append(field)
        report.update(reduced=True, final_tokens=prompt_tokens, removed_tokens=initial_tokens - prompt_tokens)

    def apply_reduction(field: str, value, reason: str) -> bool:
        nonlocal prompt, prompt_tokens
        if prompt_data[field] == value:
            return prompt_tokens <= MAX_PROMPT_TOKENS
        before_value, tokens_before = prompt_data[field], prompt_tokens
        prompt_data[field] = value
        prompt = render_prompt()
        prompt_tokens = _count_tokens(prompt)
        step = {"reason": reason, "data": field, "tokens_before": tokens_before,
                "tokens_after": prompt_tokens, "removed_tokens": tokens_before - prompt_tokens}
        if isinstance(before_value, (list, tuple)):
            step["items_before"] = len(before_value)
            step["items_after"] = len(value) if isinstance(value, (list, tuple)) else 0
        record_step(step, [field])
        logger.warning(
            "GeneralAgent prompt reduced (session_id=%s reason=%s tokens=%s limit=%s)",
            session_id,
            reason,
            prompt_tokens,
            MAX_PROMPT_TOKENS,
        )
        return prompt_tokens <= MAX_PROMPT_TOKENS

    dropped_units = set()

    def trim_by_priority(candidates, reason: str) -> bool:
        """Drops the fewest of `candidates` (lowest priority first) that makes
        the prompt fit, or all of them. User model and entities are cut
        together, in one priority order."""
        nonlocal prompt, prompt_tokens
        candidates = [unit for unit in candidates if unit.id not in dropped_units]
        if not candidates:
            return prompt_tokens <= MAX_PROMPT_TOKENS
        tokens_before = prompt_tokens

        def render_without(count):
            dropped = frozenset(dropped_units | {unit.id for unit in candidates[:count]})
            prompt_data["user_model"] = render_user_model_text(dropped)
            prompt_data["user_entities"] = entities_without(user_entities, dropped)
            text = render_prompt()
            return text, _count_tokens(text)

        # Fewer dropped never means fewer tokens: bisect for the smallest count.
        text, tokens = render_without(len(candidates))
        count = len(candidates)
        if tokens <= MAX_PROMPT_TOKENS:
            low, high = 1, len(candidates)
            while low < high:
                middle = (low + high) // 2
                if render_without(middle)[1] <= MAX_PROMPT_TOKENS:
                    high = middle
                else:
                    low = middle + 1
            count = low
            text, tokens = render_without(count)
        removed = candidates[:count]
        dropped_units.update(unit.id for unit in removed)
        prompt, prompt_tokens = text, tokens
        fields = [field for field, kinds in (("user_model", ("item", "block")), ("user_entities", ("entity",)))
                  if any(unit.kind in kinds for unit in removed)]
        record_step({
            "reason": reason, "data": "user_model",
            "tokens_before": tokens_before, "tokens_after": prompt_tokens,
            "removed_tokens": tokens_before - prompt_tokens,
            "items_before": len(candidates), "items_after": len(candidates) - count,
            "max_removed_priority": max(unit.priority for unit in removed),
            "removed": [{"unit": unit.id, "label": unit.label, "priority": unit.priority} for unit in removed[:50]],
        }, fields)
        logger.warning(
            "GeneralAgent prompt reduced (session_id=%s reason=%s units=%s/%s max_priority=%s tokens=%s limit=%s)",
            session_id, reason, count, len(candidates),
            max(unit.priority for unit in removed), prompt_tokens, MAX_PROMPT_TOKENS,
        )
        return prompt_tokens <= MAX_PROMPT_TOKENS

    # Keep the latest summary; older summaries are the first data removed.
    reductions = (
        ("other_summaries", "", "drop_older_summaries"),
        ("welcome_history", "", "drop_previous_welcome_messages"),
        ("previous_session_analysis", None, "drop_recurring_themes"),
        ("trait_focus_data", "", "drop_trait_context"),
    )
    for field, value, reason in reductions:
        if apply_reduction(field, value, reason):
            return prompt

    # User model items, entity facts and profile blocks below
    # PROTECTED_PRIORITY, the lowest first and only as many as needed.
    if trim_by_priority(
        [unit for unit in priority_units if unit.priority < PROTECTED_PRIORITY],
        f"trim_by_priority_below_{PROTECTED_PRIORITY}",
    ):
        return prompt

    events = prompt_data["smart_events"]
    if isinstance(events, (list, tuple)) and events:
        for keep_count in (3, 1, 0):
            if apply_reduction(
                "smart_events",
                list(events[-keep_count:]) if keep_count else [],
                f"keep_{keep_count}_smart_events",
            ):
                return prompt
    elif events and apply_reduction("smart_events", [], "drop_smart_events"):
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

    if apply_reduction("user_kpi", "", "drop_kpi_context"):
        return prompt

    # Last resort: the protected units too (goals, the opening thread, fixed facts).
    if trim_by_priority(priority_units, "trim_by_priority_all"):
        return prompt

    final_tokens = prompt_tokens
    report["failed"] = True
    logger.error(
        "GeneralAgent prompt remains over configured limit after data reduction "
        "(session_id=%s initial_tokens=%s final_tokens=%s limit=%s); "
        "high-priority context and system instructions were preserved",
        session_id,
        initial_tokens,
        final_tokens,
        MAX_PROMPT_TOKENS,
    )
    return prompt


def build_prompt(*args, modality: str = "voice", **kwargs) -> str:
    """GeneralAgent system prompt. modality="text" adapts it for text chat."""
    return _build_prompt(*args, modality=modality, **kwargs)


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
        # Filled by build_prompt with what was cut to fit the token limit;
        # shared through agent_input so the session manager can store it.
        self.prompt_reduction = {}
        agent_input["prompt_reduction"] = self.prompt_reduction

        print("========== get_starting_agent ==========")
        print("current_session_history:")
        print(self.current_session_history)
        print("previous_session_analysis:")
        print(self.previous_session_analysis)

        self.additional_tools = [end_session, get_best_guardrail, apply_guardrail,
                                  search_conversation_memory, search_knowledge_base, fetch_game, submit_game,
                                  fetch_topic, submit_answer, record_kpi_feedback,
                                  get_user_data, add_user_data, update_user_data, record_user_data_feedback]

        if ENABLE_SMARTEVENT:
            self.additional_tools.extend([
                emit_smart_event,
                update_smart_event_status,
                recall_related_events,
            ])

        super().__init__(
            name="GeneralAgent",
            instructions=build_prompt(
                self.user_id, self.session_id, last_summary=self.last_summary,
                other_summaries=self.other_summaries,
                new_user="false", user_full_name=self.user_full_name, trait_focus_data=self.trait_focus_data,
                smart_events=self.smart_events, welcome_history=self.welcome_history, created_at=self.created_at,
                user_entities=self.user_entities, user_kpi=self.user_kpi,
                previous_session_analysis=self.previous_session_analysis,
                guardrail_taxonomy=self.guardrail_taxonomy,
                user_timezone=self.user_timezone,
                current_time_context=self.current_time_context,
                previous_session_at=self.previous_session_at,
                layer_data=self.agent_input,
                modality=self.modality,
                session_context=self.session_context,
                reduction_report=self.prompt_reduction,
            ),
            tools=self.additional_tools
        )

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
        )