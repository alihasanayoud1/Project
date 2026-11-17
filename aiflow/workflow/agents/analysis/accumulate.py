"""Programmatic cumulative accumulation for the Enneagram analysis agent (Option B).

The LLM scores only the newest conversation window (stored raw in
``Analysis.response2``). This module keeps the authoritative running total in
``Analysis.response``:

* the 27 subtype scores are summed across runs,
* observations and instinct evidence are appended (audit log),
* top candidates and core-type separation are recomputed from the accumulated
  scores,
* result confidences and the instinct ranking keep the newest values, falling
  back to previous ones when the new analysis does not provide them,
* any other field the new analysis does not touch is preserved.

If there is no previous accumulated result, the new analysis becomes the initial
accumulated result.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

INSTINCTS = ("sp", "so", "sx")
# sp1, so1, sx1, sp2, ... sx9 -> matches SubtypeScores field order.
SUBTYPE_KEYS = [f"{ins}{t}" for t in range(1, 10) for ins in INSTINCTS]

_VALID_PATTERNS = {"A-A-A", "A-A-B", "A-B-A", "A-B-B", "A-B-C"}


def _f(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _present(value: Any) -> bool:
    """True when the new analysis actually carries a value for a field."""
    return value not in (None, "", [], {})


def _append(prev: Optional[List], new: Optional[List]) -> List:
    return (prev or []) + (new or [])


def _sum_scores(previous: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, float]:
    prev_scores = previous.get("scores") or {}
    new_scores = new.get("scores") or {}
    totals = {
        key: _f(prev_scores.get(key)) + _f(new_scores.get(key))
        for key in SUBTYPE_KEYS
    }
    return {key: score for key, score in totals.items() if score > 0}


def _structural_pattern(cores: List[int]) -> str:
    if len(cores) != 3:
        return "INSUFFICIENT"

    letters: Dict[int, str] = {}
    seq: List[str] = []
    nxt = ord("A")
    for core in cores:
        if core not in letters:
            letters[core] = chr(nxt)
            nxt += 1
        seq.append(letters[core])
    pattern = "-".join(seq)
    return pattern if pattern in _VALID_PATTERNS else "A-B-C"


def _core_separation(top: List[Tuple[str, float]]) -> Dict[str, Any]:
    cores = [int(subtype[2:]) for subtype, _ in top]
    distinct = list(dict.fromkeys(cores))

    family_scores: Dict[int, float] = {}
    for (_, score), core in zip(top, cores):
        family_scores[core] = family_scores.get(core, 0.0) + score
    ranked_families = sorted(family_scores.values(), reverse=True)

    if len(top) < 3:
        rel_gap = 0.0
    elif len(ranked_families) >= 2 and ranked_families[0] > 0:
        rel_gap = (ranked_families[0] - ranked_families[1]) / ranked_families[0] * 100.0
    elif ranked_families and ranked_families[0] > 0:
        rel_gap = 100.0
    else:
        rel_gap = 0.0

    within_same = len(distinct) == 1
    high_severity = len(distinct) > 1
    # Not conclusive while different core types remain close (< 25% apart).
    additional_required = len(top) < 3 or (high_severity and rel_gap < 25.0)

    return {
        "structuralPattern": _structural_pattern(cores),
        "competingCoreFamilies": distinct,
        "relativePercentageGap": round(rel_gap, 2),
        "additionalScreeningRequired": additional_required,
    }


def accumulate_enneagram(
    previous: Optional[Dict[str, Any]],
    new: Dict[str, Any],
) -> Dict[str, Any]:
    """Merge the newest window result into the previous accumulated result."""
    if not previous:
        # No previous accumulated result -> the new analysis is the initial one.
        return new

    acc = copy.deepcopy(previous)

    # Preserve/override any unforeseen keys the new analysis carries.
    for key, value in new.items():
        if key not in acc:
            acc[key] = value

    # 1) Cumulative subtype scores (the heart of Option B).
    scores = _sum_scores(previous, new)
    acc["scores"] = scores

    # 2) Append-only evidence logs.
    acc["observations"] = _append(previous.get("observations"), new.get("observations"))

    prev_instinct_evidence = previous.get("instinctEvidence") or {}
    new_instinct_evidence = new.get("instinctEvidence") or {}
    acc["instinctEvidence"] = {
        ins: _append(prev_instinct_evidence.get(ins), new_instinct_evidence.get(ins))
        for ins in INSTINCTS
    }

    # 3) Recompute ranking / top candidates from the accumulated scores.
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top = ranked[:3]

    acc["topCandidates"] = [
        {
            "subtype": subtype,
            "coreType": int(subtype[2:]),
            "instinct": subtype[:2],
            "cumulativeScore": round(score, 4),
            "rank": rank + 1,
        }
        for rank, (subtype, score) in enumerate(top)
    ]

    if top:
        acc["coreSeparation"] = _core_separation(top)

    # 4) Result: dominant read from the accumulated total; confidences kept latest.
    result = dict(previous.get("result") or {})
    result.update({k: v for k, v in (new.get("result") or {}).items() if _present(v)})

    if top:
        top_subtype, top_score = top[0]
        result["dominantSubtype"] = top_subtype
        result["dominantType"] = int(top_subtype[2:])
        separation = acc.get("coreSeparation") or {}
        result["conclusive"] = bool(
            top_score > 0 and not separation.get("additionalScreeningRequired", True)
        )

    acc["result"] = result

    # 5) Instinct ranking: keep newest when provided, else previous (already in acc).
    if _present(new.get("instinct")):
        acc["instinct"] = new["instinct"]

    return acc
