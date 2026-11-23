from asgiref.sync import sync_to_async
from pgvector.django import CosineDistance

from aiflow.models import Game
from aiflow.utils.embeddings import QUERY, get_embedding


@sync_to_async
def find_closest_game(text: str):
    if not text or not text.strip():
        return None

    query_embedding = get_embedding(text.strip(), input_type=QUERY)
    return list(
        Game.objects
        .filter(is_active=True,embedding__isnull=False,)
        .annotate(distance=CosineDistance("embedding", query_embedding))
        .order_by("distance")[:4]
    )