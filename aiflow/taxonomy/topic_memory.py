"""Pure helpers for topic pattern lines. No Django models."""

from collections import Counter, defaultdict

TOPIC_MEMORY_DAYS = 90
TOPIC_PATTERN_LIMIT = 7


def times_phrase(count):
    if count <= 1:
        return "once"
    if count <= 3:
        return "a few times"
    return "several times"


def is_topic_pattern_payload(rows):
    """True when session start loaded 90-day pattern dicts, not last-5 label rows."""
    if not isinstance(rows, list) or not rows:
        return False
    first = rows[0]
    return isinstance(first, dict) and (
        "count" in first or "last_outcome" in first or "feeling" in first
    )


def render_recurring_themes(lines):
    if not lines:
        return "(no recurring themes yet)"
    return "Recurring themes across recent sessions: " + "; ".join(lines) + "."


def format_topic_pattern_lines(patterns, max_lines=TOPIC_PATTERN_LIMIT):
    """Turn aggregated topic rows into at most 7 prompt lines."""
    lines = []
    for pattern in patterns[:max_lines]:
        label = (pattern.get("label") or pattern.get("topic_id") or "").strip()
        if not label:
            continue
        count = int(pattern.get("count") or 0)
        feeling = (pattern.get("feeling") or "").strip()
        outcome = (pattern.get("last_outcome") or "").strip()
        piece = f"{label} — {times_phrase(count)}"
        if feeling:
            piece += f", generally {feeling}"
        if outcome:
            piece += f" — last: {outcome}"
        lines.append(piece)
    return lines


def aggregate_topic_patterns(rows, taxonomy=None, limit=TOPIC_PATTERN_LIMIT):
    """Group topic-level SessionTopic dicts into at most `limit` patterns."""
    buckets = defaultdict(list)
    for row in rows:
        topic_id = row.get("topic_id")
        if not topic_id or topic_id == "miscellaneous":
            continue
        if row.get("subtopic_id"):
            continue
        buckets[topic_id].append(row)

    patterns = []
    for topic_id, items in buckets.items():
        sessions = {item.get("session_id") for item in items}
        count = len(sessions) if any(sessions) else len(items)
        feelings = [item.get("feeling") for item in items if item.get("feeling")]
        feeling = Counter(feelings).most_common(1)[0][0] if feelings else ""
        latest = max(items, key=lambda item: item.get("created_at") or 0)
        label = topic_id.replace("_", " ")
        if taxonomy is not None:
            topic = taxonomy.topic(topic_id)
            if topic is not None:
                label = topic.label
        patterns.append(
            {
                "topic_id": topic_id,
                "label": label,
                "count": count,
                "feeling": feeling,
                "last_outcome": (latest.get("outcome_note") or "").strip(),
            }
        )

    patterns.sort(key=lambda p: (-p["count"], p["label"]))
    return patterns[:limit]
