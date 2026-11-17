"""Structural rules applied to a model's category payload.

The model decides which categories fit; this module only guarantees the result is
structurally legal: known ids, subtopics under their parent, exactly one primary,
colliding ids never stored together, and Miscellaneous as a residual.

No semantic rules live here. Nothing inspects the conversation text.
"""

from dataclasses import dataclass

from aiflow.text_limits import clip_stored_text

MISSING_CONFIDENCE = 0.0
ALLOWED_FEELINGS = frozenset({"positive", "negative", "neutral", "mixed"})
MAX_OUTCOME_NOTE = 500


@dataclass(frozen=True)
class TopicTag:
    id: str
    grouping: str
    confidence: float
    is_primary: bool
    feeling: str = ""
    outcome_note: str = ""


@dataclass(frozen=True)
class SubtopicTag:
    id: str
    parent_id: str
    confidence: float


@dataclass(frozen=True)
class Classification:
    version: str
    topics: tuple[TopicTag, ...]
    subtopics: tuple[SubtopicTag, ...]
    miscellaneous: bool
    groupings: tuple[str, ...]

    def as_dict(self):
        return {
            "taxonomy_version": self.version,
            "groupings": list(self.groupings),
            "topics": [
                {
                    "id": t.id,
                    "grouping": t.grouping,
                    "confidence": t.confidence,
                    "primary": t.is_primary,
                    "feeling": t.feeling,
                    "outcome_note": t.outcome_note,
                }
                for t in self.topics
            ],
            "subtopics": [
                {"id": s.id, "parent_id": s.parent_id, "confidence": s.confidence}
                for s in self.subtopics
            ],
            "miscellaneous": self.miscellaneous,
        }

    @property
    def primary_topic_id(self):
        for topic in self.topics:
            if topic.is_primary:
                return topic.id
        return None


def _coerce_confidence(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return MISSING_CONFIDENCE
    return min(1.0, max(0.0, float(value)))


def _coerce_feeling(value):
    if not isinstance(value, str):
        return ""
    feeling = value.strip().lower()
    return feeling if feeling in ALLOWED_FEELINGS else ""


def _coerce_outcome_note(value):
    if not isinstance(value, str):
        return ""
    note = " ".join(value.split())
    return clip_stored_text(note, MAX_OUTCOME_NOTE)


def _entries(payload, key):
    value = payload.get(key)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def apply_allowlist(payload, taxonomy):
    """Keep only ids that exist in the taxonomy, de-duplicated by best confidence."""
    topics = {}
    for entry in _entries(payload, "topics"):
        topic = taxonomy.topic(entry.get("id"))
        if topic is None:
            continue
        confidence = _coerce_confidence(entry.get("confidence"))
        is_primary = bool(entry.get("primary"))
        existing = topics.get(topic.id)
        feeling = _coerce_feeling(entry.get("feeling"))
        outcome_note = _coerce_outcome_note(entry.get("outcome_note"))
        if existing is None or confidence > existing.confidence:
            topics[topic.id] = TopicTag(
                id=topic.id,
                grouping=topic.grouping,
                confidence=confidence,
                is_primary=is_primary or (existing.is_primary if existing else False),
                feeling=feeling or (existing.feeling if existing else ""),
                outcome_note=outcome_note or (existing.outcome_note if existing else ""),
            )

    subtopics = {}
    for entry in _entries(payload, "subtopics"):
        subtopic = taxonomy.subtopic(entry.get("id"))
        if subtopic is None:
            continue
        confidence = _coerce_confidence(entry.get("confidence"))
        existing = subtopics.get(subtopic.id)
        if existing is None or confidence > existing.confidence:
            # The parent comes from the taxonomy, never from the model's claim.
            subtopics[subtopic.id] = SubtopicTag(
                id=subtopic.id,
                parent_id=subtopic.parent_id,
                confidence=confidence,
            )

    return list(topics.values()), list(subtopics.values())


def enforce_exclusivity(topics, subtopics, taxonomy):
    """Never store both sides of a declared collision pair.

    The survivor is the model's own higher-ranked choice: primary first, then
    confidence. Code picks no favourite between two categories.
    """
    ranked = {t.id: (t.is_primary, t.confidence) for t in topics}
    ranked.update({s.id: (False, s.confidence) for s in subtopics})

    dropped = set()
    for collision in taxonomy.collisions:
        if collision.a in dropped or collision.b in dropped:
            continue
        if collision.a not in ranked or collision.b not in ranked:
            continue
        loser = collision.b if ranked[collision.a] >= ranked[collision.b] else collision.a
        dropped.add(loser)

    return (
        [t for t in topics if t.id not in dropped],
        [s for s in subtopics if s.id not in dropped],
    )


def repair_parents(topics, subtopics, taxonomy):
    """A subtopic implies its parent topic, so add any parent the model omitted."""
    present = {t.id for t in topics}
    repaired = list(topics)
    for subtopic in subtopics:
        if subtopic.parent_id in present:
            continue
        parent = taxonomy.topic(subtopic.parent_id)
        if parent is None:
            continue
        repaired.append(
            TopicTag(
                id=parent.id,
                grouping=parent.grouping,
                confidence=subtopic.confidence,
                is_primary=False,
            )
        )
        present.add(parent.id)
    return repaired, subtopics


def apply_limits(topics, subtopics, limits):
    """Rank every remaining topic and mark exactly one primary when any survive.

    Every topic that reached this step is kept. Subtopics whose parent was
    removed are dropped, then surviving subtopics are sorted by confidence
    and capped at limits.max_subtopics.
    """
    ordered = sorted(
        topics,
        key=lambda t: (t.is_primary, t.confidence),
        reverse=True,
    )

    kept = [
        TopicTag(
            id=t.id,
            grouping=t.grouping,
            confidence=t.confidence,
            is_primary=(index == 0),
            feeling=t.feeling,
            outcome_note=t.outcome_note,
        )
        for index, t in enumerate(ordered)
    ]

    parent_ids = {t.id for t in kept}
    surviving = sorted(
        (s for s in subtopics if s.parent_id in parent_ids),
        key=lambda s: s.confidence,
        reverse=True,
    )
    return kept, surviving[: limits.max_subtopics]


def apply_miscellaneous(topics, subtopics):
    """Miscellaneous is a residual: it fires only when nothing else survived."""
    if topics:
        return topics, subtopics, False
    return [], [], True


def derive_groupings(topics, taxonomy):
    if not topics:
        return (taxonomy.miscellaneous_id,)
    ordered = []
    for topic in topics:
        if topic.grouping not in ordered:
            ordered.append(topic.grouping)
    return tuple(ordered)


def validate(payload, taxonomy):
    """Turn a raw model payload into a structurally legal Classification."""
    if not isinstance(payload, dict):
        payload = {}

    topics, subtopics = apply_allowlist(payload, taxonomy)
    topics, subtopics = enforce_exclusivity(topics, subtopics, taxonomy)
    topics, subtopics = repair_parents(topics, subtopics, taxonomy)
    topics, subtopics = apply_limits(topics, subtopics, taxonomy.limits)
    topics, subtopics, miscellaneous = apply_miscellaneous(topics, subtopics)

    return Classification(
        version=taxonomy.version,
        topics=tuple(topics),
        subtopics=tuple(subtopics),
        miscellaneous=miscellaneous,
        groupings=derive_groupings(topics, taxonomy),
    )
