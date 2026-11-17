"""Resolve a stored KPI/NPS value into its band (1-5) / tier and descriptor.

This is the LOGIC bridge between the stored KpiResult JSON (Storage) and the
pure content in ``kpi_descriptors`` (Layer 1). It contains no scoring — it only
decides which band/tier a stored value falls into and returns the matching
description + Neuro Boost text.

Banding scheme (derived from real backend data):

* The 4 bipolar KPIs -> banded by ``status`` (+ ``inDesiredRange`` as a guard),
  NOT by ``score``. The raw ``score`` is unreliable for these: its meaning and
  direction differ per KPI (e.g. for grounded_mindset a LOW score means
  optimistic while a HIGH score means pessimistic — the reverse of the document
  axis), and it deflates when a source (HEXACO/MBTI) is missing. ``status`` is
  the authoritative side signal; ``inDesiredRange`` authoritatively marks the
  healthy middle.
  Only bands 2, 3, 4 (moderate / balanced) are produced — ``status`` does not
  distinguish "strong" (bands 1/5) from "moderate".

* The overall NPS -> banded by ``score`` against the tier ranges. Here ``score``
  IS a genuine unipolar 0-100 flexibility number (the average of the 4 KPI
  scores), so it maps cleanly onto the document's tiers.
"""

from aiflow.workflow.prompts.realtime.kpi_descriptors import (
    KPI_BANDS,
    NPS_TIERS,
    FLEXIBLE_BAND,
)

# Confirmed backend status strings -> document band (2 = moderate side A,
# 3 = healthy middle, 4 = moderate side B). "right_dominant" and
# "pseudo_awareness" are the expected symmetric strings, pending confirmation
# from further data.
STATUS_TO_BAND = {
    "bilateral_brain_functioning": {
        "left_dominant": 2,
        "bilateral_functioning": FLEXIBLE_BAND,
        "right_dominant": 4,
    },
    "integrative_reasoning": {
        "rational_dominant": 2,
        "integrative_reasoning": FLEXIBLE_BAND,
        "emotional_dominant": 4,
    },
    "grounded_mindset": {
        "pessimistic": 2,
        "grounded": FLEXIBLE_BAND,
        "overoptimistic": 4,
    },
    "evolving_awareness": {
        "low_self_awareness": 2,
        "evolving_awareness": FLEXIBLE_BAND,
        "pseudo_awareness": 4,
    },
    # Movement & Rest ("Fit Body") axis: Sedentary -> Fit Body -> Fatigued.
    # Confirmed backend status vocabulary. "insufficient_data" is handled by the
    # caller (the whole line is omitted).
    "movement_rest": {
        "balanced": FLEXIBLE_BAND,       # healthy movement/rest balance
        "sedentary": 2,                  # activity below baseline
        "approaching_overload": 4,       # load trending high
        "recovery_deficit": 4,           # load steady, recovery lagging
        "overloaded": 5,                 # load well above baseline
    },
}

# NPS coarse status -> representative tier, used only when a numeric score is
# absent. In observed data: optimal ~ Achiever range, developing ~ Builder.
NPS_STATUS_TO_TIER = {
    "optimal": 3,
    "developing": 2,
}


def _clamp_score(score):
    try:
        return max(0, min(100, int(round(float(score)))))
    except (TypeError, ValueError):
        return None


def band_from_blob(kpi_key: str, blob: dict):
    """Resolve a stored KPI JSON blob to a band number (2, 3, or 4), or None.

    Priority: ``status`` (authoritative side) -> ``inDesiredRange`` fallback.
    ``score`` is deliberately NOT used here (see module docstring).
    """
    if kpi_key not in STATUS_TO_BAND:
        return None

    blob = blob or {}

    band = STATUS_TO_BAND[kpi_key].get(blob.get("status"))
    if band is not None:
        return band

    # Unrecognized status: fall back to the healthy-middle flag.
    if blob.get("inDesiredRange") is True:
        return FLEXIBLE_BAND

    return None


def get_band_descriptor(kpi_key: str, blob: dict):
    """Return the document descriptor for a stored KPI blob, or None.

    Shape: {band, label, description, neuro_boost, in_flexible_zone}
    """
    band = band_from_blob(kpi_key, blob)
    if band is None or kpi_key not in KPI_BANDS:
        return None

    entry = KPI_BANDS[kpi_key][band]
    return {
        "band": band,
        "label": entry["label"],
        "description": entry["description"],
        "neuro_boost": entry["neuro_boost"],
        "in_flexible_zone": band == FLEXIBLE_BAND,
    }


def nps_tier_for_score(score) -> dict:
    """Return the NPS tier descriptor for a numeric 0-100 score."""
    s = _clamp_score(score)
    if s is None:
        return NPS_TIERS[1]
    for tier in NPS_TIERS.values():
        low, high = tier["range"]
        if low <= s <= high:
            return tier
    return NPS_TIERS[1]


def nps_tier_from_blob(blob: dict):
    """Resolve a stored NPS blob to its tier descriptor, or None.

    Prefers the numeric ``score`` (a genuine unipolar flexibility value);
    otherwise maps the coarse ``status`` to a representative tier.
    """
    blob = blob or {}

    score = _clamp_score(blob.get("score"))
    if score is not None:
        return nps_tier_for_score(score)

    tier_num = NPS_STATUS_TO_TIER.get(blob.get("status"))
    if tier_num is not None:
        return NPS_TIERS[tier_num]

    return None
