# aiflow/utils/semantic_search.py

from aiflow.models import History, RagChunk
from aiflow.utils.embeddings import QUERY, get_embedding_async
from channels.db import database_sync_to_async
from pgvector.django import CosineDistance
from datetime import timedelta
from django.utils import timezone

SIMILARITY_THRESHOLD = 0.40

def humanize_age(created_at, now=None):
    """Return a short human-readable age for a memory (e.g. "3 months ago")."""
    if not created_at:
        return "unknown time"

    if now is None:
        now = timezone.now()

    delta = now - created_at
    seconds = max(delta.total_seconds(), 0)
    minutes = seconds / 60
    hours = minutes / 60
    days = delta.days if delta.days > 0 else 0

    if seconds < 90:
        return "just now"
    if minutes < 60:
        return f"{int(round(minutes))} minutes ago"
    if hours < 24:
        h = int(round(hours))
        return f"{h} hour{'s' if h != 1 else ''} ago"
    if days == 1:
        return "yesterday"
    if days < 7:
        return f"{days} days ago"
    if days < 14:
        return "about a week ago"
    if days < 30:
        return f"{int(round(days / 7))} weeks ago"
    if days < 60:
        return "about a month ago"
    if days < 365:
        return f"{int(round(days / 30))} months ago"
    if days < 730:
        return "about a year ago"
    return f"{int(round(days / 365))} years ago"

def apply_scope_filter(queryset, scope, session_id=None):
    now = timezone.now()

    if scope == "current_session":
        if session_id:
            queryset = queryset.filter(
                session__session_key=session_id
            )

    elif scope == "previous_session":
        if session_id:
            queryset = queryset.exclude(
                session__session_key=session_id
            ).order_by("-created_at")

    elif scope == "today":
        queryset = queryset.filter(
            created_at__date=now.date()
        )

    elif scope == "yesterday":
        yesterday = now.date() - timedelta(days=1)

        queryset = queryset.filter(
            created_at__date=yesterday
        )

    elif scope == "last_week":
        queryset = queryset.filter(
            created_at__gte=now - timedelta(days=7)
        )

    elif scope == "last_month":
        queryset = queryset.filter(
            created_at__gte=now - timedelta(days=30)
        )

    return queryset

def search_all_history_sync(
    user_id: int,
    query_embedding: list[float],
    limit: int = 3,
    exclude_session_key=None,
    scope: str = "all",
):

    history_qs = History.objects.filter(
        user_id=user_id,
        embedding__isnull=False
    )

    if exclude_session_key and scope != "current_session":
        history_qs = history_qs.exclude(session__session_key=exclude_session_key)

    history_qs = apply_scope_filter(
        history_qs,
        scope,
        exclude_session_key
    )
    candidate_limit = max(limit * 10, 30)
    closest = (
        history_qs
        .annotate(
            distance=CosineDistance(
                "embedding",
                query_embedding
            )
        )
        .order_by("distance")[:candidate_limit]
        .values(
            "user_text",
            "assistant_text",
            "distance",
            "created_at"
        )
    )
    now = timezone.now()
    texts = []
    for row in closest:
        user_text = row.get("user_text", "")
        assistant_text = row.get("assistant_text", "")

        distance = float(row.get("distance", 1))
        similarity = 1 - distance
        if similarity < SIMILARITY_THRESHOLD:
            continue

        created_at = row.get("created_at")
        when_relative = humanize_age(created_at, now)
        when_absolute = created_at.strftime("%Y-%m-%d") if created_at else "unknown date"

        similarity_percent = round(similarity * 100,2)
        texts.append(
            f"User: {user_text}\n"
            f"Assistant: {assistant_text}\n"
            f"When: {when_relative} ({when_absolute})\n"
            f"Similarity: {similarity_percent}%"
        )
        if len(texts) >= limit:
            break


    return "\n\n---\n\n".join(texts)

async def search_all_history(user_id: int, query: str, limit: int = 3, exclude_session_key=None, scope: str = "all",):
    query_embedding = await get_embedding_async(query, input_type=QUERY)
    if query_embedding is None:
        return ""

    return await database_sync_to_async(search_all_history_sync, thread_sensitive=True)(
        user_id, query_embedding, limit, exclude_session_key, scope
    )

def search_documents_sync(query_embedding: list[float], limit: int = 4):
    """Closest RagChunk passages from the admin-uploaded knowledge base."""
    closest = (
        RagChunk.objects
        .annotate(distance=CosineDistance("embedding", query_embedding))
        .order_by("distance")[:limit]
        .values("content", "page_number", "distance", "document__title")
    )
    texts = []
    for row in closest:
        similarity = 1 - float(row["distance"])
        if similarity < SIMILARITY_THRESHOLD:
            continue
        page = f", page {row['page_number']}" if row["page_number"] else ""
        texts.append(
            f"Source: {row['document__title']}{page}\n"
            f"{row['content']}\n"
            f"Similarity: {round(similarity * 100, 2)}%"
        )
    return "\n\n---\n\n".join(texts)

async def search_documents(query: str, limit: int = 4):
    query_embedding = await get_embedding_async(query, input_type=QUERY)
    if query_embedding is None:
        return ""

    return await database_sync_to_async(search_documents_sync, thread_sensitive=True)(
        query_embedding, limit
    )