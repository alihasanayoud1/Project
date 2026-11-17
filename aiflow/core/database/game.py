from asgiref.sync import sync_to_async
from django.db.models import FloatField, Q, Value
from pgvector.django import CosineDistance

from aiflow.models import Game
from aiflow.utils.embeddings import QUERY, get_embedding


@sync_to_async
def find_closest_game(text: str):
    """Return (games, exact_match).

    A game whose name or key matches `text` wins outright; otherwise fall back
    to the 4 closest games by embedding similarity.
    """
    if not text or not text.strip():
        return None, False

    text = text.strip()
    active_games = Game.objects.filter(is_active=True)

    exact = list(
        active_games
        .filter(
            Q(title__iexact=text)
            | Q(title_en__iexact=text)
            | Q(title_es__iexact=text)
            | Q(game_key__iexact=text.replace(" ", "_"))
        )
        .annotate(distance=Value(0.0, output_field=FloatField()))[:1]
    )
    if exact:
        return exact, True

    query_embedding = get_embedding(text, input_type=QUERY)
    return list(
        active_games
        .filter(embedding__isnull=False,)
        .annotate(distance=CosineDistance("embedding", query_embedding))
        .order_by("distance")[:4]
    ), False
