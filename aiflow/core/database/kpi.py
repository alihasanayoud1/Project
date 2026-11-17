"""Load and format the user's NPS / KPI snapshot for the conversation prompt.

Only safe, qualitative content is surfaced: the status, whether the dimension is
in the healthy/flexible range, and the document band descriptor (band label,
description, and Neuro Boost tip, plus the NPS tier name + focus). All internal
fields — raw
scores, percentages, band numbers, calculation methods, data sources, weights —
are deliberately NOT included, per the NPS & KPIs disclosure rules (never reveal
internal scoring/methodology).
"""

from channels.db import database_sync_to_async

from aiflow.workflow.prompts.realtime.kpi_resolver import (
    get_band_descriptor,
    nps_tier_from_blob,
)


_DIM_NAMES = {
    "bilateral_brain_functioning": "Bilateral brain functioning",
    "integrative_reasoning": "Integrative reasoning",
    "grounded_mindset": "Grounded mindset",
    "evolving_awareness": "Evolving awareness",
    "movement_rest": "Movement & rest",
}

_STATUS_LABELS = {
    "bilateral_brain_functioning": {
        # Real status strings emitted by the backend:
        "left_dominant": "left-dominant (analytical, sequential lean)",
        "right_dominant": "right-dominant (holistic, intuitive lean)",
        "bilateral_functioning": "balanced (flexible between analytical and holistic)",
        # Legacy aliases kept for safety:
        "balanced": "balanced (flexible between analytical and holistic)",
        "bilateral": "balanced (flexible between analytical and holistic)",
    },
    "integrative_reasoning": {
        # Real status strings emitted by the backend:
        "rational_dominant": "rational-dominant (logic-led)",
        "emotional_dominant": "emotion-dominant (feeling-led)",
        "integrative_reasoning": "integrative (balances logic and emotion)",
        # Legacy aliases kept for safety:
        "integrative": "integrative (balances logic and emotion)",
        "balanced": "integrative (balances logic and emotion)",
    },
    "grounded_mindset": {
        # Real status strings emitted by the backend:
        "grounded": "grounded / realistic",
        "overoptimistic": "over-optimistic",
        "pessimistic": "over-pessimistic",
        # Legacy aliases kept for safety:
        "over_optimistic": "over-optimistic",
        "over_pessimistic": "over-pessimistic",
    },
    "evolving_awareness": {
        # Real status strings emitted by the backend:
        "evolving_awareness": "actionable self-awareness (insight is lived and acted on)",
        "low_self_awareness": "low self-awareness (limited insight into own patterns)",
        "pseudo_awareness": "pseudo-awareness (insight stays philosophical, not yet lived or acted on)",
        # Legacy aliases kept for safety:
        "genuine": "actionable self-awareness (insight is lived and acted on)",
        "genuine_awareness": "actionable self-awareness (insight is lived and acted on)",
        "actionable": "actionable self-awareness (insight is lived and acted on)",
        "low_awareness": "low self-awareness (limited insight into own patterns)",
    },
    "movement_rest": {
        # Confirmed backend statuses:
        "balanced": "balanced (movement and rest in healthy balance)",
        "sedentary": "sedentary (activity below your baseline)",
        "approaching_overload": "approaching overload (activity load trending high)",
        "overloaded": "overloaded (activity load well above baseline)",
        "recovery_deficit": "under-recovered (recovery lagging behind activity)",
    },
}

_NPS_LABELS = {
    # Real status strings emitted by the backend:
    "optimal": "flexible",
    "developing": "developing",
    # Legacy aliases kept for safety:
    "flexible": "flexible",
    "rigid": "rigid",
    "high": "flexible",
    "low": "rigid",
}


def _pretty(status):
    return (status or "unknown").replace("_", " ")


def _label(field, blob):
    status = (blob or {}).get("status")
    return _STATUS_LABELS.get(field, {}).get(status, _pretty(status))


def format_kpi_nps(latest, previous=None) -> str:
    if not latest:
        return "(no neuroplasticity data yet)"

    lines = []
    nps = latest.neuroplasticity_score or {}
    nps_label = _NPS_LABELS.get(nps.get("status"), _pretty(nps.get("status")))
    tier = nps_tier_from_blob(nps)
    if tier is not None:
        lines.append(
            f"Overall NPS: {tier['name']} tier ({nps_label}) — how flexible the "
            f"overall system is right now."
        )
        lines.append(f"  Focus: {tier['focus']}")
    else:
        lines.append(f"Overall NPS: {nps_label} — how flexible the overall system is right now.")
    lines.append('Dimensions (current tendencies; "develop" = currently outside the flexible/healthy range):')

    for field in (
        "bilateral_brain_functioning",
        "integrative_reasoning",
        "grounded_mindset",
        "evolving_awareness",
        "movement_rest",
    ):
        blob = getattr(latest, field, None) or {}

        # Omit a dimension with no usable data (e.g. movement_rest before a
        # wearable is connected: status "insufficient_data", or an empty blob).
        if not blob or blob.get("status") == "insufficient_data":
            continue

        in_range = blob.get("inDesiredRange")
        tag = "current strength" if in_range else "development area"

        # Prefer the document band descriptor (label + Neuro Boost); fall back to
        # the status label if the status is unrecognized.
        descriptor = get_band_descriptor(field, blob)
        label = descriptor["label"] if descriptor else _label(field, blob)

        note = ""
        if previous is not None:
            prev_blob = getattr(previous, field, None) or {}
            prev_range = prev_blob.get("inDesiredRange")
            if prev_range is not None and in_range is not None and prev_range != in_range:
                note = (
                    " (recently moved into a healthy range)"
                    if in_range
                    else " (recently became a development area)"
                )

        lines.append(f"- {_DIM_NAMES[field]}: {label} → {tag}{note}")
        if descriptor:
            lines.append(f"  About: {descriptor['description']}")
            lines.append(f"  Neuro Boost: {descriptor['neuro_boost']}")

    return "\n".join(lines)


@database_sync_to_async
def get_kpi_nps_block(user_id) -> str:
    from aiflow.models import KpiResult

    results = list(
        KpiResult.objects.filter(user_id=user_id).order_by("-calculation_date")[:2]
    )
    if not results:
        return "(no neuroplasticity data yet)"

    latest = results[0]
    previous = results[1] if len(results) > 1 else None
    return format_kpi_nps(latest, previous)
