"""What KAION may use from the measured profile (profiling service + backend),
and how (Flow strategy: "Definitions", Scenarios D and E, layers L2-L4).

Works on the snapshot from core/external/profile_snapshot.py. No database
access, so it can be tested on its own.

- Insight-ready: at least one facet scored low or high (never medium or
  empty) plus an Enneagram hypothesis, whatever its probability.
- Scenario E material: only those low/high facets and the two strongest
  Enneagram hypotheses, read together.
- L3: a gap in the profile becomes a topic, never a question about the gap.
- L4: a change in sleep or movement against the user's own baseline.
- L2: what the user did in the app since the last conversation.
"""

import re
from datetime import datetime, timedelta

from aiflow.core.managers.continuity import Candidate

# Plain meaning of each HEXACO facet at either end, and an everyday topic in
# which it shows. Internal: KAION never says a facet name or a score.
FACETS = {
    "SINCERITY": ("is genuine and does not flatter or manipulate to get ahead",
                  "is willing to flatter or play a role to get what they want",
                  "a time they had to choose between being honest and being liked"),
    "FAIRNESS": ("avoids taking advantage of others or bending the rules",
                 "is willing to bend rules when it pays off",
                 "a situation where a shortcut or bending a rule was tempting"),
    "GREED_AVOIDANCE": ("cares little about wealth, luxury or status",
                        "is motivated by money, nice things and status",
                        "what success and money mean to them"),
    "MODESTY": ("sees themselves as an ordinary person",
                "feels they deserve more recognition or special treatment",
                "how they feel about recognition and getting credit"),
    "FEARFULNESS": ("is wary of physical danger and avoids risk",
                    "takes physical risks easily and is hard to frighten",
                    "the riskiest thing they did and how it felt"),
    "ANXIETY": ("worries a lot, even about small things",
                "stays calm and rarely worries under pressure",
                "what tends to keep them up at night"),
    "DEPENDENCE": ("needs other people's support and reassurance in hard times",
                   "prefers to deal with problems alone",
                   "who they turn to when something goes wrong"),
    "SENTIMENTALITY": ("forms deep emotional bonds and feels others' emotions strongly",
                       "keeps an emotional distance, even in goodbyes or others' pain",
                       "a goodbye or a loss and how they handled it"),
    "SOCIAL_SELF_ESTEEM": ("feels good about themselves around others",
                           "doubts how others see them",
                           "how they feel walking into a room of new people"),
    "SOCIAL_BOLDNESS": ("is comfortable speaking up and leading in groups",
                        "holds back in groups and avoids the spotlight",
                        "the last time they spoke up in front of a group"),
    "SOCIABILITY": ("enjoys company and conversation",
                    "prefers time alone to social activities",
                    "how they like to spend a free evening"),
    "LIVELINESS": ("is energetic and upbeat",
                   "has lower energy and enthusiasm",
                   "what gives them energy on a normal day"),
    "FORGIVENESS": ("trusts again after being let down",
                    "finds it hard to let go after being wronged",
                    "someone who let them down and where things stand now"),
    "GENTLENESS": ("is mild and lenient in judging others",
                   "is critical and demanding of others",
                   "how they react when someone else makes a mistake"),
    "FLEXIBILITY": ("compromises and adapts to others easily",
                    "holds their ground and dislikes giving in",
                    "a recent disagreement and how it was settled"),
    "PATIENCE": ("stays calm and is slow to anger",
                 "gets irritated or angry quickly",
                 "what makes them lose patience"),
    "ORGANIZATION": ("likes order, plans and structure",
                     "works without much structure or tidiness",
                     "how they organise a busy week"),
    "DILIGENCE": ("works hard and pushes to reach goals",
                  "does not push themselves much",
                  "something they worked hard for"),
    "PERFECTIONISM": ("is thorough and cares about every detail",
                      "accepts some mistakes and does not polish details",
                      "a piece of work they were proud or unhappy with"),
    "PRUDENCE": ("thinks carefully before acting",
                 "acts on impulse",
                 "a quick decision they made recently"),
    "AESTHETIC_APPRECIATION": ("is moved by beauty in art, music or nature",
                               "is not drawn to art or nature",
                               "something they find beautiful"),
    "INQUISITIVENESS": ("is curious about how the world and people work",
                        "has little interest in exploring new knowledge",
                        "something they learned recently that surprised them"),
    "CREATIVITY": ("likes original ideas and trying new ways",
                   "prefers proven ways over new ideas",
                   "a problem they solved in their own way"),
    "UNCONVENTIONALITY": ("is open to unusual ideas and people",
                          "prefers the familiar and conventional",
                          "how they react to an unusual idea or person"),
}

# Everyday topics for gaps outside HEXACO (MBTI poles, agent dimensions).
TOPIC_HINTS = {
    "EXTRAVERSION": "how they recharge after a long week: with people or with quiet time",
    "INTROVERSION": "how they recharge after a long week: with people or with quiet time",
    "SENSING": "whether they rely on facts and details or on the big picture when deciding",
    "INTUITION": "whether they rely on facts and details or on the big picture when deciding",
    "THINKING": "how they make a hard decision that affects other people",
    "FEELING": "how they make a hard decision that affects other people",
    "JUDGING": "whether they like to plan ahead or keep their options open",
    "PERCEIVING": "whether they like to plan ahead or keep their options open",
    "BRAIN_DOMINANCE": "how they approach a new problem: step by step or by feel",
    "MINDSET": "how they react when something does not go their way",
    "INTEGRATIVE_REASONING": "how they weigh logic and feelings in a decision",
    "SELF_AWARENESS": "a recent moment when they reacted in a way that surprised them",
}

MBTI_TEXT = {
    "EXTRAVERSION": "draws energy from being with people",
    "INTROVERSION": "draws energy from time alone",
    "SENSING": "trusts facts and concrete details",
    "INTUITION": "trusts patterns and the big picture",
    "THINKING": "decides mainly by logic",
    "FEELING": "decides mainly by values and the people involved",
    "JUDGING": "likes plans, structure and closure",
    "PERCEIVING": "likes to keep options open",
}

AGENT_TEXT = {
    "brain_dominance": {"left": "tends to approach things analytically, step by step",
                        "right": "tends to approach things intuitively, as a whole"},
    "mindset": {"positive": "tends to read situations with a positive, growth-minded outlook",
                "negative": "tends to read situations with a negative or fixed outlook"},
    "integrative_reasoning": {"thinking": "leans on logic more than feelings when deciding",
                              "feeling": "leans on feelings more than logic when deciding"},
    "self_awareness": {"genuine": "shows genuine self-awareness",
                       "pseudo": "may describe themselves differently from how they act"},
}

# Profiling facets kept as user-model items (core/database/profile_items.py).
PROFILE_ITEM_DOMAIN = "profile_trait"


def profile_item_key(facet_key):
    return "profile_" + re.sub(r"[^a-z0-9]+", "_", str(facet_key).lower()).strip("_")


ACTIVITY_LOOKBACK_DAYS = 3
MAX_ACTIVITY_CANDIDATES = 2


def _parse_dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        from django.utils import timezone
        parsed = timezone.make_aware(parsed)
    return parsed


def facet_text(facet):
    meaning = FACETS.get(facet.get("name"))
    if not meaning:
        return f"{facet.get('name', '').replace('_', ' ').lower()} is {facet.get('level', '').lower()}"
    return meaning[0] if facet.get("level") == "HIGH" else meaning[1]


def extreme_facets(snapshot):
    return [f for f in (snapshot or {}).get("facets") or [] if f.get("level") in ("LOW", "HIGH")]


def topic_hint(trait_key):
    name = str(trait_key).split(":")[-1]
    if name in ("LEFT", "RIGHT", "POSITIVE", "NEGATIVE", "GENUINE", "PSEUDO"):
        name = str(trait_key).split(":")[1] if trait_key.count(":") >= 2 else name
    if name in FACETS:
        return FACETS[name][2]
    return TOPIC_HINTS.get(name)


def gap_topics(snapshot, limit=3):
    """Everyday topics that would fill what the profile is missing, the
    profiling service's current focus first."""
    snapshot = snapshot or {}
    topics, seen = [], set()
    for key in list(snapshot.get("focus_traits") or []) + list(snapshot.get("missing_traits") or []):
        hint = topic_hint(key)
        if hint and hint not in seen:
            seen.add(hint)
            topics.append({"trait": key, "topic": hint})
        if len(topics) >= limit:
            break
    return topics


def enneagram_types(enneagram):
    return [t for t in ((enneagram or {}).get("types") or []) if t.get("core_type")]


def insight_readiness(snapshot, enneagram):
    """Scenario D or E. None when there is no snapshot, so the caller keeps
    its behaviour from before profiling data was available."""
    if not snapshot:
        return None
    facets = extreme_facets(snapshot)
    types = enneagram_types(enneagram)
    return {
        "ready": bool(facets) and bool(types),
        "facets": [{"name": f["name"], "level": f["level"], "text": facet_text(f)} for f in facets],
        "has_enneagram": bool(types),
        "gap_topics": gap_topics(snapshot),
    }


def measured_profile(snapshot):
    """The prompt-ready part of the snapshot (no raw scores)."""
    if not snapshot:
        return None
    agent = []
    for name, data in (snapshot.get("agent") or {}).items():
        side = (data or {}).get("side")
        text = AGENT_TEXT.get(name, {}).get(side)
        if not text:
            continue
        agreement = data.get("agreement") or {}
        if agreement.get("agrees") is True:
            certainty = agreement.get("confidence") or 0.8
        elif agreement.get("agrees") is False:
            certainty = 0.4
        else:
            certainty = 0.5
        agent.append({"name": name, "text": text, "certainty": round(certainty, 2)})
    mbti = [
        f"{MBTI_TEXT.get(str(item['pole']).upper(), str(item['pole']).lower())}"
        + (" (clearly)" if item.get("strength") == "high" else "")
        for item in (snapshot.get("mbti") or {}).get("clear") or []
    ]
    return {
        "facets": [{"name": f["name"], "level": f["level"], "text": facet_text(f)}
                   for f in extreme_facets(snapshot)],
        "mbti": mbti,
        "agent": agent,
        "trends": snapshot.get("trends") or [],
        "gap_topics": gap_topics(snapshot),
    }


def _model_profile_items(model):
    """(keys the user rejected, whether any profile item is in the model)."""
    rejected, present = set(), False
    for bucket, items in (model or {}).items():
        for item in items or []:
            if not str(item.get("key") or "").startswith("profile_"):
                continue
            if bucket == "rejected":
                rejected.add(item["key"])
            elif bucket in ("validated", "provisional", "profile"):
                present = True
    return rejected, present


def apply_profile(context, snapshot):
    """Adds the measured profile and the insight state to a session context.
    Facets the user rejected are left out. When the facets are already user
    model items they are not repeated in the MEASURED PROFILE block.
    Scenario E.2: the early picture is offered only to an insight-ready user."""
    rejected, in_model = _model_profile_items(context.get("model"))
    if snapshot and rejected:
        snapshot = {**snapshot, "facets": [
            f for f in snapshot.get("facets") or [] if profile_item_key(f["key"]) not in rejected
        ]}
    profile = measured_profile(snapshot)
    if profile and in_model:
        profile["facets"] = []
    context["profile"] = profile
    insight = insight_readiness(snapshot, context.get("enneagram"))
    context["insight"] = insight
    if insight is not None and not insight["ready"]:
        context["offer_initial_synthesis"] = False
    return context


# --------------------------------------------------------------------------
# Opening candidates (L2 app activity, L4 body signals)
# --------------------------------------------------------------------------

def _event_label(event):
    kind = (event.get("type") or "").replace("_", " ").lower()
    name = event.get("name") or ""
    if "game" in kind:
        verb = "started" if "start" in kind else "played"
        return f"{verb} the game {name}".strip() if name else f"{verb} a game"
    if "nps" in kind or "metric" in kind or "screen" in kind:
        return f"looked at their {name or 'NPS'} screen in the app"
    return f"{kind} {name}".strip()


def activity_candidates(snapshot, since, now):
    """What the user did in the app since the last conversation (L2:
    important activities), at most MAX_ACTIVITY_CANDIDATES."""
    since = _parse_dt(since) or (now - timedelta(days=ACTIVITY_LOOKBACK_DAYS))
    since = max(since, now - timedelta(days=ACTIVITY_LOOKBACK_DAYS))
    grouped = {}
    for event in (snapshot or {}).get("activity") or []:
        at = _parse_dt(event.get("at"))
        if at is None or at < since or at > now:
            continue
        label = _event_label(event)
        if not label:
            continue
        count, latest = grouped.get(label, (0, at))
        grouped[label] = (count + 1, max(latest, at))
    candidates = []
    for label, (count, latest) in sorted(grouped.items(), key=lambda kv: kv[1][1], reverse=True):
        times = f" ({count} times)" if count > 1 else ""
        candidates.append(Candidate(
            key=f"activity:{label}:{latest.date().isoformat()}",
            kind="activity",
            text=f"Since the last conversation the user {label}{times}.",
            status="confirmed", salience=0.5, created_at=latest, source="app_activity",
            topics=("brain_neuroplasticity",),
        ))
    return candidates[:MAX_ACTIVITY_CANDIDATES]


BODY_LABELS = {"steps": "movement (daily steps)", "sleep": "sleep"}


def body_candidates(snapshot, now):
    """L4: sleep or movement clearly away from the user's own baseline. The
    text has no numbers: KAION asks about the change, not the measurement."""
    health = (snapshot or {}).get("health") or {}
    last_sync = _parse_dt(health.get("last_sync"))
    candidates = []
    for metric, data in (health.get("metrics") or {}).items():
        deviation = (data or {}).get("deviation_pct")
        if deviation is None:
            continue
        from aiflow.core.external.profile_snapshot import HEALTH_DEVIATION_MIN_PCT
        if abs(deviation) < HEALTH_DEVIATION_MIN_PCT:
            continue
        direction = "well above" if deviation > 0 else "well below"
        label = BODY_LABELS.get(metric, metric)
        stamp = (last_sync or now).date().isoformat()
        candidates.append(Candidate(
            key=f"body:{metric}:{stamp}",
            kind="body_signal",
            text=f"The user's {label} has been {direction} their usual lately.",
            status="confirmed", salience=0.6, created_at=last_sync or now, source="health",
            topics=("health",),
        ))
    return candidates


# --------------------------------------------------------------------------
# Objective data for the session-end synthesis
# --------------------------------------------------------------------------

def objective_lines(snapshot):
    """Measured lines for objective_summary(): profile, body, app activity,
    behaviour and trends. [] without a snapshot."""
    if not snapshot:
        return []
    lines = []
    facets = extreme_facets(snapshot)
    if facets:
        lines.append("Profile facets scored low or high: " + "; ".join(
            f"{f['name'].replace('_', ' ').lower()} {f['level'].lower()}" for f in facets) + ".")
    kpis = (snapshot.get("kpis") or {}).get("dimensions") or {}
    outside = [name for name, data in kpis.items() if data.get("in_range") is False]
    if outside:
        lines.append("KPI dimensions outside the desired range: " + ", ".join(outside) + ".")
    for metric, data in ((snapshot.get("health") or {}).get("metrics") or {}).items():
        deviation = data.get("deviation_pct")
        if deviation is not None:
            lines.append(f"Wearable {metric}: {deviation:+.0f}% against the user's own baseline.")
    events = snapshot.get("activity") or []
    if events:
        counts = {}
        for event in events:
            label = _event_label(event)
            counts[label] = counts.get(label, 0) + 1
        top = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
        lines.append("Recent app activity: " + "; ".join(f"{label} ×{n}" for label, n in top) + ".")
    behaviour = snapshot.get("behavior") or {}
    if behaviour:
        lines.append("Behaviour variables: " + "; ".join(
            f"{name} {data['value']} (n={data['sample']})" for name, data in list(behaviour.items())[:6]) + ".")
    for trend in snapshot.get("trends") or []:
        lines.append(
            f"Over the last weeks, {trend['key'].replace('_', ' ').lower()} went from "
            f"{trend['from']['side']} ({trend['from']['value']:.0f}) to {trend['to']['side']} ({trend['to']['value']:.0f})."
        )
    return lines
