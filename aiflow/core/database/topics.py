import logging
from datetime import timedelta

from channels.db import database_sync_to_async
from django.db import transaction
from django.utils import timezone

from aiflow.models import History, SessionTopic, TopicCategory, UserSession
from aiflow.taxonomy.topic_memory import (
    TOPIC_MEMORY_DAYS,
    TOPIC_PATTERN_LIMIT,
    aggregate_topic_patterns,
)

logger = logging.getLogger(__name__)

_GROUPING_TO_TOPIC_CATEGORY = {
    "professional": TopicCategory.PROFESSIONAL,
    "personal": TopicCategory.PERSONAL,
    "abstract": TopicCategory.ABSTRACT,
    "miscellaneous": TopicCategory.MISCELLANEOUS,
}


def save_session_topics_sync(session_key, classification):
    """Replace this session's category rows and tag its turns with the grouping.

    Re-running for the same session is safe: rows are rewritten, not appended.
    A successful no-tag result deletes this session's previous topic rows and
    clears ``History.topic_category``. A ``None`` classification is a model
    failure and is not saved, so existing rows stay.
    """
    if classification is None:
        return False

    try:
        session = UserSession.objects.get(session_key=session_key)
    except UserSession.DoesNotExist:
        return False

    rows = _rows_for(session, classification)

    with transaction.atomic():
        SessionTopic.objects.filter(session=session).delete()
        SessionTopic.objects.bulk_create(rows)

        history = History.objects.filter(session=session)
        if classification.topics:
            grouping = classification.groupings[0] if classification.groupings else None
            category = _GROUPING_TO_TOPIC_CATEGORY.get(grouping)
            if category:
                history.update(topic_category=category)
        else:
            # Nullable column. A successful no-tag must not leave miscellaneous behind.
            history.update(topic_category=None)

    return True


def _rows_for(session, classification):
    rows = [
        SessionTopic(
            session=session,
            topic_id=topic.id,
            grouping=topic.grouping,
            confidence=topic.confidence,
            is_primary=topic.is_primary,
            taxonomy_version=classification.version,
            feeling=topic.feeling,
            outcome_note=topic.outcome_note,
        )
        for topic in classification.topics
    ]
    groupings = {topic.id: topic.grouping for topic in classification.topics}
    rows.extend(
        SessionTopic(
            session=session,
            topic_id=subtopic.parent_id,
            subtopic_id=subtopic.id,
            grouping=groupings.get(subtopic.parent_id, ""),
            confidence=subtopic.confidence,
            taxonomy_version=classification.version,
        )
        for subtopic in classification.subtopics
    )
    return rows


save_session_topics = database_sync_to_async(save_session_topics_sync)


def get_recent_topic_memory_sync(
    user_id,
    current_session_key=None,
    days=TOPIC_MEMORY_DAYS,
    limit=TOPIC_PATTERN_LIMIT,
):
    """Load topic feeling/outcome from the lookback window and return pattern dicts."""
    cutoff = timezone.now() - timedelta(days=days)
    queryset = SessionTopic.objects.filter(
        session__user_id=user_id,
        created_at__gte=cutoff,
        subtopic_id="",
    ).exclude(topic_id="miscellaneous")
    if current_session_key:
        queryset = queryset.exclude(session__session_key=current_session_key)

    rows = list(
        queryset.values(
            "topic_id",
            "subtopic_id",
            "feeling",
            "outcome_note",
            "created_at",
            "session_id",
        )
    )
    try:
        from aiflow.taxonomy import get_taxonomy
        taxonomy = get_taxonomy()
    except Exception:
        taxonomy = None
    return aggregate_topic_patterns(rows, taxonomy=taxonomy, limit=limit)


get_recent_topic_memory = database_sync_to_async(get_recent_topic_memory_sync)


@database_sync_to_async
def get_session_topics(session_key):
    return list(
        SessionTopic.objects.filter(session__session_key=session_key).values(
            "topic_id", "subtopic_id", "grouping", "confidence", "is_primary",
            "feeling", "outcome_note",
        )
    )
