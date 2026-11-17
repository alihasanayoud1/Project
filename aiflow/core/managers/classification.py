import logging
import os

from aiflow.core.database.topics import save_session_topics_sync
from aiflow.models import History, SessionTopic, UserSession
from aiflow.taxonomy import TaxonomyError, get_taxonomy, validate
from aiflow.workflow.agents.base.analyze import Analyze

logger = logging.getLogger(__name__)

CLASSIFIER_ENABLED_KEY = "TOPIC_CLASSIFIER_ENABLED"
# Matches the readiness gate in update_session_analysis_flag.
MIN_HISTORY_ROWS = 3

_analyzer = Analyze()


def classifier_enabled():
    """Kill switch: when off, no analyze call is made and no categories stored."""
    return os.getenv(CLASSIFIER_ENABLED_KEY, "true").strip().lower() not in {"0", "false", "off", "no"}


def build_classification_text(messages):
    """Whole-chat string shared by every classification caller.

    Callers pass the full history, opening row included. The first row is the
    synthetic greeting and is dropped. Rows with ``is_harmful`` set are dropped.
    Get-to-know-you rows are kept.
    """
    if not messages:
        return ""

    parts = []
    for msg in messages[1:]:
        if not isinstance(msg, dict) or msg.get("is_harmful"):
            continue
        user_text = msg.get("user_text") or ""
        assistant_text = msg.get("assistant_text") or ""
        parts.append(f"User: {user_text}\nAssistant: {assistant_text}\n\n")
    return "".join(parts)


def classify_conversation(conversation_text, messages=None):
    """Return (session_analyze payload, Classification or None).

    On success the payload carries categories, topic, topics, subtopics, and
    optional detail_level. ``topic`` is the primary label string. ``topics``
    lists every kept topic label, primary first. On classifier-off / taxonomy /
    LLM failure the payload is empty (`{}`) and classification is None —
    callers should not invent substitute analysis fields.

    When ``messages`` is given, it is the full history and replaces
    ``conversation_text``. The shared builder drops the greeting and harmful rows.
    """
    if messages is not None:
        conversation_text = build_classification_text(messages)

    if not classifier_enabled():
        return {}, None

    try:
        taxonomy = get_taxonomy()
    except TaxonomyError:
        logger.exception("Taxonomy is unusable; skipping classification")
        return {}, None

    raw = _analyzer.analyze_history(conversation_text)
    if raw is None:
        return {}, None

    classification = validate(raw, taxonomy)
    payload = {
        "categories": classification.as_dict(),
        "topic": _primary_label(classification, taxonomy),
        "topics": _topic_labels(classification, taxonomy),
        "subtopics": [
            taxonomy.subtopic(s.id).label for s in classification.subtopics
        ],
    }
    detail_level = raw.get("detail_level")
    if detail_level in {"low", "medium", "high"}:
        payload["detail_level"] = detail_level
    return payload, classification


def _primary_label(classification, taxonomy):
    """Keep the legacy free-text `topic` key populated for existing API consumers."""
    if classification.miscellaneous:
        return taxonomy.miscellaneous_label
    topic = taxonomy.topic(classification.primary_topic_id)
    return topic.label if topic else None


def _topic_labels(classification, taxonomy):
    """Every kept topic label, in classification order (primary first).

    A topic the taxonomy can no longer resolve is skipped so a stale id cannot
    crash the payload.
    """
    labels = []
    for tag in classification.topics:
        topic = taxonomy.topic(tag.id)
        if topic is None:
            continue
        label = getattr(topic, "label", None)
        if not label:
            continue
        labels.append(label)
    return labels


def classify_session_sync(session_key, force=False):
    """Classify one stored session by key. Returns True when categories were saved.

    Used by the backfill command and by the idle-session cron, whose sessions
    never pass through close_session and would otherwise stay unclassified.
    """
    try:
        session = UserSession.objects.get(session_key=session_key)
    except UserSession.DoesNotExist:
        return False

    try:
        taxonomy = get_taxonomy()
    except TaxonomyError:
        logger.exception("Taxonomy is unusable; skipping session_key=%s", session_key)
        return False

    already_done = SessionTopic.objects.filter(
        session=session, taxonomy_version=taxonomy.version
    ).exists()
    if already_done and not force:
        return False

    rows = list(
        History.objects.filter(session=session)
        .order_by("created_at")
        .values("user_text", "assistant_text", "is_harmful")
    )
    if len(rows) < MIN_HISTORY_ROWS:
        return False

    payload, classification = classify_conversation("", rows)
    if classification is None:
        return False

    session.session_analyze = payload
    session.save(update_fields=["session_analyze"])
    save_session_topics_sync(session_key, classification)
    return True
