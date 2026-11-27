"""Structural rules applied to a model's category payload.

The model decides which categories fit; this module only guarantees the result is
structurally legal: known ids, subtopics under their parent, exactly one primary,
the broad ``__self`` subtopic when a kept topic has no subtopic, and Miscellaneous
only as an explicit residual. With no surviving topics, only JSON true is
Miscellaneous. An explicit false, a missing flag, or any other value is no tag.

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


def apply_limits(topics, subtopics):
    """Rank every remaining topic and mark exactly one primary when any survive.

    Every topic that reached this step is kept. Subtopics whose parent was
    removed are dropped, then every surviving subtopic is sorted by confidence.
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
    return kept, surviving


def ensure_broad_subtopics(topics, subtopics, taxonomy):
    """Attach ``{topic_id}__self`` when a kept topic has no surviving subtopic."""
    covered = {subtopic.parent_id for subtopic in subtopics}
    ensured = list(subtopics)
    for topic in topics:
        if topic.id in covered:
            continue
        broad_id = f"{topic.id}__self"
        if taxonomy.subtopic(broad_id) is None:
            continue
        ensured.append(
            SubtopicTag(
                id=broad_id,
                parent_id=topic.id,
                confidence=topic.confidence,
            )
        )
        covered.add(topic.id)
    return topics, ensured


def _miscellaneous_explicitly_true(payload):
    """True only for JSON true. The string "true" is not true; a missing key is not true."""
    return (
        isinstance(payload, dict)
        and "miscellaneous" in payload
        and payload["miscellaneous"] is True
    )


def apply_miscellaneous(topics, subtopics, payload):
    """Decide the miscellaneous flag without reading conversation text.

    Any surviving topic clears the flag. With no topics, only an explicit true
    is Miscellaneous. A missing flag, an explicit false, or any other value is
    no tag.
    """
    if topics:
        return topics, subtopics, False
    if _miscellaneous_explicitly_true(payload):
        return [], [], True
    return [], [], False


def derive_groupings(topics, taxonomy, miscellaneous=False):
    """Groupings of the surviving topics, in first-seen order.

    Explicit Miscellaneous maps to that grouping. A no-tag result maps to
    nothing, so a later save does not stamp turns as miscellaneous.
    """
    if not topics:
        if miscellaneous:
            return (taxonomy.miscellaneous_id,)
        return ()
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
    topics, subtopics = repair_parents(topics, subtopics, taxonomy)
    topics, subtopics = apply_limits(topics, subtopics)
    topics, subtopics, miscellaneous = apply_miscellaneous(topics, subtopics, payload)
    if miscellaneous:
        # Explicit residual: the miscellaneous topic and its dashed __self label.
        # Confidence 0 stands in when the model gave no confidence.
        misc = taxonomy.topic(taxonomy.miscellaneous_id)
        topics = [
            TopicTag(
                id=misc.id,
                grouping=misc.grouping,
                confidence=MISSING_CONFIDENCE,
                is_primary=True,
            )
        ]
        subtopics = []
    topics, subtopics = ensure_broad_subtopics(topics, subtopics, taxonomy)

    return Classification(
        version=taxonomy.version,
        topics=tuple(topics),
        subtopics=tuple(subtopics),
        miscellaneous=miscellaneous,
        groupings=derive_groupings(topics, taxonomy, miscellaneous),
    )
