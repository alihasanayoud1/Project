"""The user's current Enneagram read, for the conversation.

The personality analysis ("Enneagram Score") accumulates subtype scores per
user and keeps its top candidates (see agents/analysis/accumulate.py). It
runs on two separate tracks, nightly and at session close; the newest saved
result of either is used here.
"""

import logging

from aiflow.models import Analysis

logger = logging.getLogger(__name__)

ENNEAGRAM_ANALYSIS_NAME = "Enneagram Score"
INSTINCTS = ("SP", "SO", "SX")


def _candidate(subtype, score):
    subtype = str(subtype or "").upper()
    if len(subtype) < 3 or subtype[:2] not in INSTINCTS or not subtype[2:].isdigit():
        return None
    core = int(subtype[2:])
    if not 1 <= core <= 9:
        return None
    try:
        score = float(score)
    except (TypeError, ValueError):
        return None
    if score <= 0:
        return None
    return {"subtype": subtype, "core_type": core, "instinct": subtype[:2], "score": round(score, 4)}


def top_enneagram_candidates(response, limit=2) -> list:
    """The best `limit` subtypes from an accumulated result: its ranked
    topCandidates, or its scores when it has no ranking yet. Each carries a
    weight relative to the strongest (Flow strategy: "1sp = 1.0, 3sp = 0.7")."""
    if not isinstance(response, dict):
        return []
    found = []
    for item in response.get("topCandidates") or []:
        if isinstance(item, dict):
            candidate = _candidate(item.get("subtype"), item.get("cumulativeScore", item.get("score")))
            if candidate:
                found.append(candidate)
    if not found and isinstance(response.get("scores"), dict):
        found = [c for c in (_candidate(k, v) for k, v in response["scores"].items()) if c]
    found.sort(key=lambda c: c["score"], reverse=True)
    top = found[:limit]
    if top:
        strongest = top[0]["score"]
        for candidate in top:
            candidate["weight"] = round(candidate["score"] / strongest, 2)
    return top


# The analysis may call a result conclusive while its own type confidence is
# still low; KAION treats it as settled only above this.
SETTLED_MIN_CONFIDENCE = 0.6


def _ratio(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value / 100 if value > 1 else value


def is_settled(result) -> bool:
    """Conclusive, and (when the analysis reports one) a type confidence of at
    least SETTLED_MIN_CONFIDENCE."""
    if not isinstance(result, dict) or not result.get("conclusive"):
        return False
    confidence = _ratio(result.get("typeConfidence"))
    return confidence is None or confidence >= SETTLED_MIN_CONFIDENCE


def _from_snapshot(snapshot, limit):
    """Fallback when there is no local analysis: the profiling service's
    conversation result, then its test result (core types only)."""
    enneagram = (snapshot or {}).get("enneagram") or {}
    conversation = enneagram.get("conversation") or {}
    if conversation.get("top"):
        confidence = conversation.get("type_confidence")
        return {
            "types": conversation["top"][:limit],
            "conclusive": is_settled({"conclusive": conversation.get("conclusive"), "typeConfidence": confidence}),
            "screening_required": bool(conversation.get("screening_required")),
            "source": "profiling_conversation",
        }
    test = enneagram.get("test") or {}
    if test.get("top"):
        return {
            "types": test["top"][:limit],
            "conclusive": False,
            "screening_required": False,
            "source": "profiling_test",
        }
    return None


def latest_enneagram_hypotheses(user_id, limit=2, snapshot=None) -> dict | None:
    """The top `limit` Enneagram subtypes from the user's newest analysis, or
    from the profiling snapshot when there is none. None when neither has a
    positive score. Never raises."""
    try:
        row = (
            Analysis.objects.filter(user_id=user_id, name=ENNEAGRAM_ANALYSIS_NAME)
            .exclude(response__isnull=True)
            .order_by("-created_at")
            .only("id", "source", "response", "created_at")
            .first()
        )
        types = top_enneagram_candidates(row.response, limit) if row is not None else []
        if not types:
            return _from_snapshot(snapshot, limit)
        result = row.response.get("result") if isinstance(row.response.get("result"), dict) else {}
        separation = row.response.get("coreSeparation") if isinstance(row.response.get("coreSeparation"), dict) else {}
        return {
            "types": types,
            "conclusive": is_settled(result),
            "screening_required": bool(separation.get("additionalScreeningRequired")),
            "source": row.source,
            "analysis_id": row.pk,
            "analysed_at": row.created_at.isoformat() if row.created_at else None,
        }
    except Exception:
        logger.exception("Could not load the Enneagram result (user_id=%s)", user_id)
        return None
