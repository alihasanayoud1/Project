"""Opening-strategy scoring: should KAION open with a previous thread or let
the user set today's agenda? No Django, so it can be tested on its own.

Implements "RETRIEVAL RANKING FOR STARTERS_PROPOSAL" and Conversation
Orchestration §8 / §16:

    R = 0.25G + 0.20O + 0.15S + 0.15C + 0.10T + 0.10E + 0.05V

At session start the user has said nothing yet, so C (current-context
relevance) cannot be observed. R is then computed over the factors that can
be, and normalised by their weight (0.85), so the 0.75 / 0.50 thresholds keep
their meaning.

Pipeline: hard filter → deduplicate → score → rank → threshold →
naturalness gate. Ranking ("should KAION think about this now?") is kept
apart from evidence confidence ("how sure is KAION that it is true?").
"""

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

WEIGHTS = {"G": 0.25, "O": 0.20, "S": 0.15, "C": 0.15, "T": 0.10, "E": 0.10, "V": 0.05}

CONTINUITY_THRESHOLD = 0.75   # lead the opening with the thread
CONTEXT_THRESHOLD = 0.50      # keep it ready, but open neutrally

# Evidence confidence by status (proposal §3). Rejected never reaches scoring.
STATUS_CONFIDENCE = {
    "confirmed": 1.0,
    "supported": 0.8,
    "hypothesis": 0.5,
    "unknown": 0.25,
    "rejected": 0.0,
}
MIN_EVIDENCE = 0.2
# Flow strategy L5.2: a conclusion from memory that is less than 60% likely is
# not assumed. It never leads the opening, and in the conversation KAION asks
# the user what they want instead of building on it.
ASSUMPTION_CERTAINTY_MIN = 0.60

# Open-loop strength by kind (proposal §5).
OPEN_LOOP_STRENGTH = {
    "event": 1.0,        # explicit future event with an expected outcome
    "commitment": 0.8,   # the user committed to trying something
    "experiment": 0.8,   # the user is testing a behavioral change
    "habit": 0.8,        # a habit the user recently started or changed (L2)
    "routine": 0.3,      # a recurring habit or routine, as a light check-in (L2)
    "unresolved": 0.6,   # important unresolved problem or decision
    "activity": 0.6,     # something the user did in the app since last time (L2)
    "nps": 0.6,          # new NPS results since the last conversation (L3)
    "body_signal": 0.6,  # sleep or movement away from the user's baseline (L4)
    "goal": 0.3,         # meaningful goal, no explicit continuation
    "theme": 0.3,
    "closed": 0.0,
}

# Days for an item to lose half its temporal relevance (proposal §4: a
# meeting tomorrow decays fast, a life goal slowly).
DEFAULT_HALF_LIFE_DAYS = {
    "event": 3,
    "commitment": 7,
    "experiment": 10,
    "habit": 10,
    "unresolved": 14,
    "activity": 2,
    "nps": 5,
    "body_signal": 3,
    "theme": 30,
    "goal": 90,
}

# A commitment from less than this long ago has not had time to be tried.
MIN_HOURS_BEFORE_FOLLOW_UP = 24
MIN_TEMPORAL = 0.05
MAX_PER_CLASS = 20             # best candidates kept per source (proposal §2)


@dataclass
class Candidate:
    key: str
    kind: str
    text: str
    status: str = "unknown"
    confidence: float | None = None
    goal_relevance: float = 0.5
    salience: float = 0.5
    current_relevance: float | None = None   # None at session start
    created_at: datetime | None = None
    due_at: datetime | None = None
    half_life_days: float | None = None
    item_id: int | None = None
    sensitive: bool = False        # e.g. grief: context only, never an opener
    already_surfaced: bool = False # already followed up in an earlier opening
    source: str = ""
    topics: tuple = ()             # taxonomy topic ids, for the avoid-topics filter
    factors: dict = field(default_factory=dict)
    score: float = 0.0


@dataclass
class OpeningDecision:
    strategy: str                  # "continuity" | "context_available" | "neutral"
    thread: Candidate | None
    ranked: list
    gate_reason: str = ""


def follow_up_phase(due_at, at):
    """"before" while the expected time is still ahead, otherwise "after".
    Asking how someone is preparing does not use up asking how it went."""
    return "before" if due_at is not None and at < due_at else "after"


def _clamp(value, low=0.0, high=1.0):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return low
    if math.isnan(value):
        return low
    return max(low, min(high, value))


def certainty(status, confidence=None):
    """How likely a remembered item is to be true, 0-1: its evidence status,
    scaled by its own confidence when it has one."""
    base = STATUS_CONFIDENCE.get(status, STATUS_CONFIDENCE["unknown"])
    if confidence is None:
        return base
    return base * _clamp(confidence)


def evidence_confidence(candidate):
    return certainty(candidate.status, candidate.confidence)


def validation(candidate):
    return 1.0 if candidate.status == "confirmed" else 0.0


def _decay(days, half_life):
    if not half_life or half_life <= 0:
        return 1.0
    return math.exp(-math.log(2) * max(0.0, days) / half_life)


def temporal_relevance(candidate, now):
    """T: is it recent, or has the expected event now happened?"""
    half_life = candidate.half_life_days or DEFAULT_HALF_LIFE_DAYS.get(candidate.kind, 14)

    if candidate.due_at is not None:
        days_after = (now - candidate.due_at).total_seconds() / 86400
        if days_after >= 0:
            # The event should have happened: the best time to ask is now,
            # fading as it gets old news.
            return _decay(days_after, half_life)
        days_before = -days_after
        # Upcoming: worth a "how are you preparing" only when close.
        return 0.6 if days_before <= 2 else 0.2

    if candidate.created_at is None:
        return 0.5
    age = now - candidate.created_at
    if candidate.kind in ("commitment", "experiment", "habit") and age < timedelta(hours=MIN_HOURS_BEFORE_FOLLOW_UP):
        return 0.2
    return _decay(age.total_seconds() / 86400, half_life)


def hard_filter(candidates, now, avoid_topics=()):
    """Drop what must never reach ranking: rejected, closed, too uncertain,
    too stale to matter (proposal §2), or about a topic the user asked KAION
    not to raise."""
    avoid = set(avoid_topics or ())
    kept = []
    for candidate in candidates:
        if candidate.status == "rejected" or candidate.kind == "closed":
            continue
        if avoid and avoid.intersection(candidate.topics or ()):
            continue
        if evidence_confidence(candidate) < MIN_EVIDENCE:
            continue
        if temporal_relevance(candidate, now) < MIN_TEMPORAL:
            continue
        if not (candidate.text or "").strip():
            continue
        kept.append(candidate)
    return kept


def _dedupe_key(text):
    return re.sub(r"[^a-z0-9 ]", "", (text or "").lower()).strip()[:80]


_STOPWORDS = {
    "the", "and", "for", "with", "about", "from", "that", "this", "their", "they", "them",
    "his", "her", "was", "were", "will", "would", "has", "have", "had", "user", "since",
    "last", "next", "into", "onto", "over", "after", "before", "some", "more", "less",
}
# The same thread reached through two sources (an open loop and the smart
# event for it, or the last summary): Jaccard overlap of their content words.
SAME_THREAD_OVERLAP = 0.5
SAME_THREAD_MIN_SHARED = 2
SOURCE_PRIORITY = {"smart_event": 4, "open_loop": 3, "habit": 2, "goal_state": 2, "last_summary": 1}


def _content_words(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in _STOPWORDS}


def _same_thread(a, b):
    words_a, words_b = _content_words(a.text), _content_words(b.text)
    shared = len(words_a & words_b)
    if shared < SAME_THREAD_MIN_SHARED:
        return False
    return shared / len(words_a | words_b) >= SAME_THREAD_OVERLAP


def _strength(candidate):
    return (OPEN_LOOP_STRENGTH.get(candidate.kind, 0), SOURCE_PRIORITY.get(candidate.source, 0))


def deduplicate(candidates):
    """One candidate per thread: the same text, or the same thread from
    another source; the stronger kind (then source) is kept."""
    best = {}
    for candidate in candidates:
        key = _dedupe_key(candidate.text)
        current = best.get(key)
        if current is None or OPEN_LOOP_STRENGTH.get(candidate.kind, 0) > OPEN_LOOP_STRENGTH.get(current.kind, 0):
            best[key] = candidate
    kept = []
    for candidate in sorted(best.values(), key=_strength, reverse=True):
        if any(other.source != candidate.source and _same_thread(other, candidate) for other in kept):
            continue
        kept.append(candidate)
    return kept


def score(candidate, now):
    factors = {
        "G": _clamp(candidate.goal_relevance),
        "O": OPEN_LOOP_STRENGTH.get(candidate.kind, 0.3),
        "S": _clamp(candidate.salience),
        "T": temporal_relevance(candidate, now),
        "E": evidence_confidence(candidate),
        "V": validation(candidate),
    }
    if candidate.current_relevance is not None:
        factors["C"] = _clamp(candidate.current_relevance)
    weight = sum(WEIGHTS[name] for name in factors)
    candidate.factors = {name: round(value, 3) for name, value in factors.items()}
    candidate.score = round(sum(WEIGHTS[name] * value for name, value in factors.items()) / weight, 3)
    return candidate.score


def naturalness_gate(candidate, now):
    """Would a thoughtful person who knows the user ask about this now?
    Returns "" when it passes, otherwise the reason it does not."""
    if candidate.sensitive:
        return "sensitive"
    if candidate.already_surfaced:
        return "already_followed_up"
    if evidence_confidence(candidate) < ASSUMPTION_CERTAINTY_MIN:
        return "below_60_percent"
    if candidate.factors.get("T", temporal_relevance(candidate, now)) < 0.5:
        return "not_timely"
    if candidate.kind in ("goal", "theme"):
        # Bringing up a goal with nothing new to ask is showing off memory.
        return "no_open_question"
    return ""


def decide_opening(candidates, now, avoid_topics=()):
    ranked = deduplicate(hard_filter(candidates, now, avoid_topics))
    for candidate in ranked:
        score(candidate, now)
    ranked.sort(key=lambda c: c.score, reverse=True)
    # Keep only the best few of each class (open loops, goals, plans, summary).
    per_class, kept = {}, []
    for candidate in ranked:
        count = per_class.get(candidate.source, 0)
        if count < MAX_PER_CLASS:
            per_class[candidate.source] = count + 1
            kept.append(candidate)
    ranked = kept

    for candidate in ranked:
        if candidate.score < CONTINUITY_THRESHOLD:
            break
        reason = naturalness_gate(candidate, now)
        if not reason:
            return OpeningDecision("continuity", candidate, ranked)

    if ranked and ranked[0].score >= CONTEXT_THRESHOLD:
        top = ranked[0]
        reason = naturalness_gate(top, now) if top.score >= CONTINUITY_THRESHOLD else "below_threshold"
        return OpeningDecision("context_available", top, ranked, gate_reason=reason)
    return OpeningDecision("neutral", None, ranked, gate_reason="nothing_salient")
