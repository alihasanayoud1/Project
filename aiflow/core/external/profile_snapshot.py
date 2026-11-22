"""Measured data about the user from the profiling service and the backend.

One snapshot per user gathers the nine read endpoints the chat can use (the
"KAION – Profiling & Backend" Postman collection):

  profiling: tests/enneagram|hexaco|mbti/results, recommendations/context,
             conversation-profile/{id} and its /history, behavior-variables/{id}
  backend:   api/health-data/status, api/user-activity/history

It is fetched off the conversation path (a Celery task after each session and
once a day) and kept in Redis, so a session start reads it without waiting on
the network. normalize() keeps only what is safe to use:

- a facet in missedTraits was not answered: it is neither low nor high;
- a tied MBTI pair, or an agent split inside NEUTRAL_BAND, is no signal;
- health data needs the user's consent and a ready baseline;
- a behaviour variable needs at least MIN_BEHAVIOUR_SAMPLE samples.
"""

import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import httpx
from django.utils import timezone

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = float(os.getenv("PROFILE_SNAPSHOT_TIMEOUT_SECONDS", "8"))
CACHE_TTL_SECONDS = int(os.getenv("PROFILE_SNAPSHOT_TTL_SECONDS", str(36 * 3600)))
CACHE_KEY = "kaion:profile_snapshot:{user_id}"

HISTORY_PAGE_SIZE = 50
HISTORY_MAX_PAGES = 4
ACTIVITY_LIMIT = 50
NEUTRAL_BAND = (45, 55)          # agent splits inside it carry no signal
MIN_BEHAVIOUR_SAMPLE = 5
TREND_WINDOW_DAYS = 28
TREND_MIN_CHANGE = 10            # points on the 0-100 agent scale
# Health deviation from the user's own baseline worth raising. The backend
# sends either a ratio (0.25) or a percentage (25); both are read as 25%.
HEALTH_DEVIATION_MIN_PCT = 20

EXTREME_LEVELS = ("LOW", "HIGH")


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------

def profiling_base_url() -> str:
    explicit = os.getenv("PROFILING_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    recommendation = os.getenv("RECOMMENDATION_URL", "") or ""
    idx = recommendation.find("/recommendations")
    return (recommendation[:idx] if idx != -1 else recommendation).rstrip("/")


def _backend():
    # Read at call time, so settings changed after import (and tests) apply.
    from aiflow.core.external import backend
    return backend.BACKEND_BASE_URL, backend.INTERNAL_API_TOKEN


def endpoint_specs(user_id, session_key="*") -> dict:
    """name → (url, headers, params) for every endpoint that is configured."""
    uid = str(user_id)
    specs = {}
    base = profiling_base_url()
    if base:
        who = {"x-user-id": uid}
        specs["enneagram"] = (f"{base}/tests/enneagram/results", who, None)
        specs["hexaco"] = (f"{base}/tests/hexaco/results", who, None)
        specs["mbti"] = (f"{base}/tests/mbti/results", who, None)
        specs["context"] = (
            f"{base}/recommendations/context", {**who, "x-session-id": str(session_key or "*")}, None,
        )
        specs["conversation_profile"] = (f"{base}/conversation-profile/{uid}", {}, None)
        specs["conversation_history"] = (
            f"{base}/conversation-profile/{uid}/history", {}, {"page": 1, "limit": HISTORY_PAGE_SIZE},
        )
        specs["behavior"] = (f"{base}/behavior-variables/{uid}", {}, None)
    backend_url, token = _backend()
    if backend_url and token:
        auth = {"X-Internal-Token": token}
        specs["health"] = (f"{backend_url}/api/health-data/status/", auth, {"user_id": uid})
        specs["activity"] = (
            f"{backend_url}/api/user-activity/history/", auth, {"user_id": uid, "limit": ACTIVITY_LIMIT},
        )
    return specs


def _get_json(client, url, headers, params):
    try:
        response = client.get(url, headers=headers, params=params)
    except Exception as exc:
        return None, f"error: {type(exc).__name__}"
    if response.status_code != 200:
        return None, f"http_{response.status_code}"
    try:
        return response.json(), "ok"
    except ValueError:
        return None, "not_json"


def _get_history(client, url, headers, params):
    """All pages of the conversation-profile history, up to HISTORY_MAX_PAGES."""
    body, status = _get_json(client, url, headers, params)
    if not isinstance(body, dict):
        return body, status
    items = list(body.get("data") or [])
    total_pages = (body.get("pagination") or {}).get("totalPages") or 1
    page = 1
    while page < min(total_pages, HISTORY_MAX_PAGES):
        page += 1
        more, more_status = _get_json(client, url, headers, {**(params or {}), "page": page})
        if not isinstance(more, dict):
            break
        items.extend(more.get("data") or [])
    return {"data": items, "pagination": body.get("pagination")}, status


def fetch_raw(user_id, session_key="*", timeout=TIMEOUT_SECONDS):
    """(bodies, statuses) of every configured endpoint, fetched in parallel.
    A failed endpoint has no body and a status other than "ok"."""
    specs = endpoint_specs(user_id, session_key)
    if not specs:
        return {}, {}

    def one(item):
        name, (url, headers, params) = item
        getter = _get_history if name == "conversation_history" else _get_json
        return name, *getter(client, url, headers, params)

    with httpx.Client(timeout=timeout, headers={"accept": "application/json"}) as client:
        with ThreadPoolExecutor(max_workers=len(specs)) as pool:
            results = list(pool.map(one, specs.items()))
    bodies = {name: body for name, body, _ in results if body is not None}
    statuses = {name: status for name, _, status in results}
    return bodies, statuses


# --------------------------------------------------------------------------
# Normalising
# --------------------------------------------------------------------------

def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().rstrip("%"))
        except ValueError:
            return None
    if isinstance(value, dict):
        for key in ("percent", "pct", "percentage", "deviation", "value", "ratio"):
            if key in value:
                return _number(value[key])
    return None


def _parse_dt(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed


def _trait_parts(key):
    parts = str(key).split(":")
    system = parts[0] if parts else ""
    return system, parts[1] if len(parts) > 1 else "", parts[-1] if len(parts) > 2 else (parts[1] if len(parts) > 1 else "")


def _facets(context):
    """HEXACO facets scored LOW or HIGH, never one the user did not answer."""
    missed = set(context.get("missedTraits") or [])
    levels = {}
    for source in ("secondaryTraitFocus", "primaryTraitFocus"):
        for key, level in (context.get(source) or {}).items():
            levels.setdefault(key, level)
    facets = []
    for key, level in levels.items():
        system, dimension, name = _trait_parts(key)
        if system != "HEXACO" or key in missed:
            continue
        level = str(level or "").upper()
        if level in EXTREME_LEVELS:
            facets.append({"key": key, "dimension": dimension, "name": name, "level": level})
    facets.sort(key=lambda f: (f["dimension"], f["name"]))
    return facets


def _mbti(body):
    clear, unclear = [], []
    for pair, data in ((body or {}).get("mbti") or {}).items():
        if not isinstance(data, dict):
            continue
        poles = {name: _number((value or {}).get("score")) for name, value in (data.get("poles") or {}).items()}
        scores = [score for score in poles.values() if score is not None]
        tied = len(scores) == 2 and scores[0] == scores[1]
        strength = str(data.get("dominantPoleStrength") or "").lower()
        if tied or not data.get("dominantPole") or strength == "low":
            unclear.append(pair)
        else:
            clear.append({"pair": pair, "pole": data["dominantPole"], "strength": strength or "medium"})
    return {"clear": clear, "unclear": unclear}


def _agreement(block):
    agreement = (block or {}).get("agreement") or {}
    if not isinstance(agreement, dict) or agreement.get("agrees") is None:
        return None
    return {"agrees": bool(agreement["agrees"]), "confidence": _number(agreement.get("confidence"))}


AGENT_DIMENSIONS = {
    "brainDominance": "brain_dominance",
    "mindset": "mindset",
    "integrativeReasoning": "integrative_reasoning",
    "selfAwareness": "self_awareness",
}


def _split(results):
    """(side, value) of a two-sided 0-100 split, or (None, value) inside the
    neutral band."""
    if not isinstance(results, dict):
        return None, None
    numbers = {k: _number(v) for k, v in results.items() if _number(v) is not None}
    if len(numbers) != 2:
        return None, None
    side, value = max(numbers.items(), key=lambda kv: kv[1])
    if NEUTRAL_BAND[0] <= value <= NEUTRAL_BAND[1]:
        return None, value
    return side, value


def _agent(profile, hexaco, mbti):
    agreements = {
        "brain_dominance": _agreement((hexaco or {}).get("brainDominance")),
        "integrative_reasoning": _agreement((mbti or {}).get("integrativeReasoning")),
    }
    agent = {}
    for api_key, name in AGENT_DIMENSIONS.items():
        side, value = _split((profile or {}).get(api_key))
        agent[name] = {"side": side, "value": value, "agreement": agreements.get(name)}
    return agent


def _enneagram(body):
    from aiflow.core.database.enneagram import top_enneagram_candidates

    body = body or {}
    test_raw = body.get("enneagram") or {}
    test = None
    if test_raw:
        top = []
        for item in test_raw.get("topHypotheses") or []:
            try:
                core = int(item.get("type"))
            except (TypeError, ValueError, AttributeError):
                continue
            if 1 <= core <= 9:
                top.append({"core_type": core, "instinct": None, "weight": _number(item.get("weight"))})
        test = {
            "top": top[:2],
            "type_code": test_raw.get("typeCode"),
            "confidence": _number(test_raw.get("confidence")),
            "complete": bool(test_raw.get("isComplete")),
            "answered": test_raw.get("answeredQuestions"),
            "total": test_raw.get("totalQuestions"),
        }
    conversation = None
    accumulated = ((body.get("conversation") or {}).get("accumulatedResult")) or {}
    if accumulated:
        result = accumulated.get("result") or {}
        separation = accumulated.get("coreSeparation") or {}
        conversation = {
            "top": top_enneagram_candidates(accumulated, 2),
            "conclusive": bool(result.get("conclusive")),
            "type_confidence": _number(result.get("typeConfidence")),
            "screening_required": bool(separation.get("additionalScreeningRequired")),
            "competing": separation.get("competingCoreFamilies") or [],
        }
    return {"test": test, "conversation": conversation}


def _kpis(context):
    raw = context.get("kpiResults") or {}
    kpis = {}
    for name, blob in raw.items():
        if isinstance(blob, dict):
            kpis[name] = {
                "score": _number(blob.get("score")),
                "status": blob.get("status"),
                "in_range": blob.get("inDesiredRange"),
            }
    return {"date": raw.get("calculationDate"), "dimensions": kpis} if kpis else None


HEALTH_METRICS = {"steps": "movement", "sleep": "sleep"}


def _health(body):
    """Only with the user's consent, and per metric only once its baseline is ready."""
    if not isinstance(body, dict) or not body.get("healthConsent"):
        return None
    readiness = body.get("readiness") or {}
    latest = body.get("latestMetrics") or {}
    deviation = body.get("deviationFromBaseline") or {}
    metrics = {}
    for metric, readiness_key in HEALTH_METRICS.items():
        if not (readiness.get(readiness_key) or {}).get("ready"):
            continue
        dev = _number(deviation.get(metric))
        if dev is not None and abs(dev) <= 1.5:
            dev *= 100          # a ratio, read as a percentage
        metrics[metric] = {"latest": latest.get(metric), "deviation_pct": None if dev is None else round(dev, 1)}
    if not metrics:
        return None
    return {"metrics": metrics, "last_sync": body.get("lastSuccessfulSyncAt")}


def _event(raw):
    if not isinstance(raw, dict):
        return None
    meta = raw.get("metadata") or raw.get("data") or raw.get("payload") or {}
    meta = meta if isinstance(meta, dict) else {}
    kind = raw.get("eventType") or raw.get("event_type") or raw.get("type") or raw.get("action")
    name = (
        raw.get("name") or raw.get("gameName") or raw.get("screen") or raw.get("title")
        or meta.get("gameName") or meta.get("game_name") or meta.get("name") or meta.get("screen")
        or meta.get("metric")
    )
    at = raw.get("createdAt") or raw.get("created_at") or raw.get("timestamp") or raw.get("occurredAt")
    if not kind and not name:
        return None
    return {"type": str(kind or "")[:60], "name": str(name or "")[:80], "at": at}


def _activity(body):
    events = (body or {}).get("events") if isinstance(body, dict) else body
    return [e for e in (_event(raw) for raw in (events or [])) if e]


def _behaviour(body):
    kept = {}
    for name, value in (body or {}).items():
        if not isinstance(value, dict) or "sampleSize" not in value:
            continue
        sample = _number(value.get("sampleSize")) or 0
        if value.get("value") is not None and sample >= MIN_BEHAVIOUR_SAMPLE:
            kept[name] = {"value": value["value"], "sample": int(sample)}
    return kept


def _lead(numbers):
    """The leading side of a two-sided split, or "mixed" inside NEUTRAL_BAND."""
    side, value = max(numbers.items(), key=lambda kv: kv[1])
    if NEUTRAL_BAND[0] <= value <= NEUTRAL_BAND[1]:
        return "mixed", value
    return side, value


def _trends(history, now):
    """Agent results whose leading side changed, or moved by TREND_MIN_CHANGE
    points, over the last TREND_WINDOW_DAYS."""
    since = now - timedelta(days=TREND_WINDOW_DAYS)
    series = {}
    for item in (history or {}).get("data") or []:
        at = _parse_dt(item.get("analyzedAt"))
        results = item.get("results")
        if at is None or at < since or not isinstance(results, dict):
            continue
        numbers = {k: _number(v) for k, v in results.items() if _number(v) is not None}
        if len(numbers) != 2:
            continue
        series.setdefault(item.get("analysisKey") or "", []).append((at, numbers))
    trends = []
    for key, points in series.items():
        if not key or len(points) < 2:
            continue
        points.sort(key=lambda p: p[0])
        first, last = points[0][1], points[-1][1]
        first_side, first_value = _lead(first)
        last_side, last_value = _lead(last)
        change = last.get(last_side, 0) - first.get(last_side, 0)
        if first_side != last_side or abs(change) >= TREND_MIN_CHANGE:
            trends.append({
                "key": key,
                "from": {"side": first_side, "value": first_value},
                "to": {"side": last_side, "value": last_value},
                "since": points[0][0].date().isoformat(),
            })
    return trends


def normalize(bodies, statuses=None, now=None, user_id=None) -> dict:
    """One snapshot dict from the raw bodies. Each part is independent: a
    malformed body leaves its part empty."""
    now = now or timezone.now()
    context = bodies.get("context") or {}
    snapshot = {
        "user_id": user_id,
        "fetched_at": now.isoformat(),
        "sources": dict(statuses or {}),
        "facets": [],
        "missing_traits": list(context.get("missedTraits") or []),
        "focus_traits": list((context.get("primaryTraitFocus") or {}).keys()),
        "question_mix": context.get("questionMix") or None,
        "mbti": {"clear": [], "unclear": []},
        "agent": {},
        "enneagram": {"test": None, "conversation": None},
        "kpis": None,
        "health": None,
        "activity": [],
        "behavior": {},
        "trends": [],
    }
    parts = {
        "facets": lambda: _facets(context),
        "mbti": lambda: _mbti(bodies.get("mbti")),
        "agent": lambda: _agent(bodies.get("conversation_profile"), bodies.get("hexaco"), bodies.get("mbti")),
        "enneagram": lambda: _enneagram(bodies.get("enneagram")),
        "kpis": lambda: _kpis(context),
        "health": lambda: _health(bodies.get("health")),
        "activity": lambda: _activity(bodies.get("activity")),
        "behavior": lambda: _behaviour(bodies.get("behavior")),
        "trends": lambda: _trends(bodies.get("conversation_history"), now),
    }
    for name, build in parts.items():
        try:
            snapshot[name] = build()
        except Exception:
            logger.exception("Profile snapshot part %s failed (user_id=%s)", name, user_id)
    return snapshot


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

def _redis():
    import redis
    from django.conf import settings

    url = getattr(settings, "REDIS_URL", None)
    if not url:
        from chatbot.redis_utils import build_redis_url
        url = build_redis_url()
    return redis.Redis.from_url(url, socket_timeout=1.0, socket_connect_timeout=1.0)


def store_snapshot(snapshot) -> bool:
    try:
        _redis().set(
            CACHE_KEY.format(user_id=snapshot["user_id"]), json.dumps(snapshot, default=str), ex=CACHE_TTL_SECONDS,
        )
        return True
    except Exception:
        logger.exception("Could not cache the profile snapshot (user_id=%s)", snapshot.get("user_id"))
        return False


def load_snapshot(user_id):
    """The cached snapshot, or None. Never raises and never calls the APIs."""
    try:
        raw = _redis().get(CACHE_KEY.format(user_id=user_id))
        return json.loads(raw) if raw else None
    except Exception:
        logger.exception("Could not read the profile snapshot (user_id=%s)", user_id)
        return None


def refresh_snapshot(user_id, session_key="*"):
    """Fetch, normalise and cache. Returns the new snapshot, or the cached one
    when every endpoint failed. Never raises."""
    try:
        bodies, statuses = fetch_raw(user_id, session_key)
    except Exception:
        logger.exception("Profile snapshot fetch failed (user_id=%s)", user_id)
        bodies, statuses = {}, {}
    if not bodies:
        logger.warning("Profile snapshot: no endpoint answered (user_id=%s statuses=%s)", user_id, statuses)
        return load_snapshot(user_id)
    snapshot = normalize(bodies, statuses, user_id=user_id)
    store_snapshot(snapshot)
    try:
        from aiflow.core.database.profile_items import sync_profile_items
        sync_profile_items(user_id, snapshot)
    except Exception:
        logger.exception("Profile items sync failed (user_id=%s)", user_id)
    try:
        from aiflow.core.database import create_log
        create_log(
            input_data={"user_id": user_id},
            output_data={
                "sources": statuses,
                "facets": len(snapshot["facets"]),
                "health": bool(snapshot["health"]),
                "activity": len(snapshot["activity"]),
                "trends": len(snapshot["trends"]),
            },
            log_type="API",
            name="Profile Snapshot",
        )
    except Exception:
        logger.exception("Could not log the profile snapshot (user_id=%s)", user_id)
    logger.info("Profile snapshot refreshed (user_id=%s statuses=%s)", user_id, statuses)
    return snapshot
