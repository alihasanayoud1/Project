"""Load and structurally validate the category taxonomy.

The JSON file is the single source of truth for category ids. Nothing outside it
is a valid label. This module has no Django or network dependency so it can be
unit tested on its own.

Every main topic has a self-duplicate subtopic: id ``{topic_id}__self``,
label equal to the parent, parent_id set to that topic. The diagram draws this
as the dashed box, including when the topic also has distinct children, so a
subtopic id never collides with a topic id.
"""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

CATEGORIES_PATH = Path(__file__).with_name("categories.json")


class TaxonomyError(ValueError):
    """Raised when categories.json is missing, unreadable or inconsistent."""


@dataclass(frozen=True)
class Topic:
    id: str
    label: str
    grouping: str
    definition: str
    hint: str


@dataclass(frozen=True)
class Subtopic:
    id: str
    label: str
    parent_id: str
    definition: str


@dataclass(frozen=True)
class Collision:
    a: str
    b: str
    hint: str


@dataclass(frozen=True)
class Limits:
    max_topics: int
    min_confidence: float
    margin: float
    max_subtopics: int


@dataclass(frozen=True)
class Taxonomy:
    version: str
    groupings: tuple[str, ...]
    topics: tuple[Topic, ...]
    subtopics: tuple[Subtopic, ...]
    collisions: tuple[Collision, ...]
    limits: Limits
    miscellaneous_id: str
    miscellaneous_label: str
    miscellaneous_definition: str

    def topic(self, topic_id):
        return self._topics_by_id.get(topic_id)

    def subtopic(self, subtopic_id):
        return self._subtopics_by_id.get(subtopic_id)

    def grouping_of(self, topic_id):
        topic = self.topic(topic_id)
        return topic.grouping if topic else None

    def subtopics_of(self, topic_id):
        return tuple(s for s in self.subtopics if s.parent_id == topic_id)

    @property
    def _topics_by_id(self):
        return {t.id: t for t in self.topics}

    @property
    def _subtopics_by_id(self):
        return {s.id: s for s in self.subtopics}


def _require(condition, message):
    if not condition:
        raise TaxonomyError(message)


def _build(raw):
    try:
        groupings = tuple(raw["groupings"])
        topics = tuple(
            Topic(
                id=t["id"],
                label=t["label"],
                grouping=t["grouping"],
                definition=t["definition"],
                hint=t.get("hint", ""),
            )
            for t in raw["topics"]
        )
        subtopics = tuple(
            Subtopic(
                id=s["id"],
                label=s["label"],
                parent_id=s["parent_id"],
                definition=s["definition"],
            )
            for s in raw["subtopics"]
        )
        collisions = tuple(
            Collision(a=c["a"], b=c["b"], hint=c.get("hint", ""))
            for c in raw["collisions"]
        )
        limits_raw = raw["limits"]
        limits = Limits(
            max_topics=int(limits_raw["max_topics"]),
            min_confidence=float(limits_raw["min_confidence"]),
            margin=float(limits_raw["margin"]),
            max_subtopics=int(limits_raw["max_subtopics"]),
        )
        misc = raw["miscellaneous"]
        expected = raw["expected_counts"]
        taxonomy = Taxonomy(
            version=raw["version"],
            groupings=groupings,
            topics=topics,
            subtopics=subtopics,
            collisions=collisions,
            limits=limits,
            miscellaneous_id=misc["id"],
            miscellaneous_label=misc["label"],
            miscellaneous_definition=misc["definition"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise TaxonomyError(f"categories.json is malformed: {exc}") from exc

    _validate(taxonomy, expected)
    return taxonomy


def _validate(taxonomy, expected_counts):
    topic_ids = [t.id for t in taxonomy.topics]
    subtopic_ids = [s.id for s in taxonomy.subtopics]

    _require(len(set(topic_ids)) == len(topic_ids), "duplicate topic id")
    _require(len(set(subtopic_ids)) == len(subtopic_ids), "duplicate subtopic id")
    _require(
        not set(topic_ids) & set(subtopic_ids),
        "an id is used as both a topic and a subtopic",
    )
    _require(
        taxonomy.miscellaneous_id in topic_ids,
        "miscellaneous must be listed as a main topic",
    )
    misc_topic = taxonomy.topic(taxonomy.miscellaneous_id)
    _require(
        misc_topic is not None and misc_topic.grouping == "miscellaneous",
        "miscellaneous topic must use grouping miscellaneous",
    )

    for topic in taxonomy.topics:
        _require(
            topic.grouping in taxonomy.groupings,
            f"topic {topic.id} has unknown grouping {topic.grouping}",
        )
    for subtopic in taxonomy.subtopics:
        _require(
            subtopic.parent_id in topic_ids,
            f"subtopic {subtopic.id} has unknown parent {subtopic.parent_id}",
        )
    known = set(topic_ids) | set(subtopic_ids)
    for collision in taxonomy.collisions:
        _require(
            collision.a in known and collision.b in known,
            f"collision references unknown id: {collision.a} / {collision.b}",
        )
        _require(collision.a != collision.b, "collision pair references one id twice")

    _require(
        len(topic_ids) == int(expected_counts["topics"]),
        f"expected {expected_counts['topics']} topics, found {len(topic_ids)}",
    )
    _require(
        len(subtopic_ids) == int(expected_counts["subtopics"]),
        f"expected {expected_counts['subtopics']} subtopics, found {len(subtopic_ids)}",
    )

    limits = taxonomy.limits
    _require(limits.max_topics >= 1, "max_topics must be at least 1")
    _require(0.0 <= limits.min_confidence <= 1.0, "min_confidence must be within 0..1")
    _require(0.0 <= limits.margin <= 1.0, "margin must be within 0..1")
    _require(limits.max_subtopics >= 0, "max_subtopics must not be negative")


@lru_cache(maxsize=1)
def get_taxonomy(path=None):
    """Return the parsed taxonomy, cached for the life of the process."""
    source = Path(path) if path else CATEGORIES_PATH
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise TaxonomyError(f"cannot read {source}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise TaxonomyError(f"{source} is not valid JSON: {exc}") from exc
    return _build(raw)
