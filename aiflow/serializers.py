
from rest_framework import serializers
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from aiflow.models import  UserSession, Analysis, UserProfile
from rest_framework import serializers
from django.db.models import Prefetch
from aiflow.models import UserSession, Analysis, AnalysisSource, History, SessionTopic, SmartEvent, EventStatus, ChatMessage, ChatMessageType
from aiflow.taxonomy.loader import get_taxonomy
import json


import logging
logger = logging.getLogger(__name__)

# Canonical display-name -> analysisKey mapping, shared by every serializer/view
# that needs to bucket Analysis rows. "Goals_Challenges" was previously stored
# as "Profiling" (see aiflow/tasks/analysis.py AGENTS_NEW) before that agent was
# renamed, so both raw names must resolve to the same analysisKey or historical
# rows fall into the null/dropped bucket instead of Goals_Challenges.
ANALYSIS_MAP = {
    "Hemisphere Score": "BRAIN_DOMINANCE",
    "Mindset Score": "MINDSET",
    "Emotional Rational Score": "INTEGRATIVE_REASONING",
    "Self Awareness": "SELF_AWARENESS",
    "Tone Mind": "TONE_MIND",
    "Goals Challenges": "Goals_Challenges",
    "Goals_Challenges": "Goals_Challenges",
    "Profiling": "Goals_Challenges",
    "Enneagram": "ENNEAGRAM",
    "Enneagram Score": "ENNEAGRAM",
}

ALL_ANALYSIS_KEYS = [
    "BRAIN_DOMINANCE",
    "MINDSET",
    "INTEGRATIVE_REASONING",
    "SELF_AWARENESS",
    "TONE_MIND",
    "Goals_Challenges",
    "ENNEAGRAM"
]

# Reverse of ANALYSIS_MAP, collapsing every raw name that maps to a given
# analysisKey into one list, so filtering by analysisKey (e.g. the Admin
# analysis-list API) matches both current and historical display names.
ANALYSIS_KEY_TO_NAMES: dict[str, list[str]] = {}
for _display_name, _key in ANALYSIS_MAP.items():
    ANALYSIS_KEY_TO_NAMES.setdefault(_key, []).append(_display_name)

# Analysis.source -> analysisType in API responses: which run produced the row.
#   daily          nightly batch over all of the day's sessions
#   session_close  run once for a single session when it closed
ANALYSIS_TYPE_MAP = {
    AnalysisSource.DAILY: "daily",
    AnalysisSource.SESSION: "session_close",
}
ANALYSIS_TYPES = list(ANALYSIS_TYPE_MAP.values())


def analysis_type(source) -> str | None:
    """analysisType for an Analysis.source value (None if unknown)."""
    return ANALYSIS_TYPE_MAP.get(source)


class InitSessionSerializer(serializers.Serializer):
    session_id = serializers.CharField(required=True, allow_blank=False)
    user_id = serializers.IntegerField(required=True)
    client_time = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=64,
    )
    client_utc = serializers.DateTimeField(required=False)
    utc_offset_minutes = serializers.IntegerField(required=False)
    timezone = serializers.CharField(
        required=False,
        allow_blank=False,
        max_length=64,
    )

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise serializers.ValidationError("Invalid IANA timezone.")
        return value


def turn_text_messages_prefetch():
    """User/bot ChatMessage rows of each History turn, in order, as
    history.text_messages (one query for a whole page of turns)."""
    return Prefetch(
        "messages",
        queryset=ChatMessage.objects.filter(
            message_type__in=[ChatMessageType.USER, ChatMessageType.BOT]
        ).order_by("created_at", "position", "id"),
        to_attr="text_messages",
    )


class HistoryItemSerializer(serializers.ModelSerializer):
    """One item per turn, same fields as always. The texts are read from the
    turn's ChatMessage rows; turns without them (sessions saved before
    ChatMessage, hidden opener turns) use the History row's own text."""

    user_text = serializers.SerializerMethodField()
    assistant_text = serializers.SerializerMethodField()

    class Meta:
        model = History
        fields = ["id", "user_text", "assistant_text", "topic_category", "agent_name", "created_at"]

    def _text_messages(self, obj):
        if not hasattr(obj, "text_messages"):
            obj.text_messages = list(
                obj.messages.filter(
                    message_type__in=[ChatMessageType.USER, ChatMessageType.BOT]
                ).order_by("created_at", "position", "id")
            )
        return obj.text_messages

    def _joined(self, obj, message_type, separator, fallback):
        parts = [m.content for m in self._text_messages(obj) if m.message_type == message_type]
        return separator.join(parts) if parts else fallback

    def get_user_text(self, obj):
        return self._joined(obj, ChatMessageType.USER, "\n", obj.user_text)

    def get_assistant_text(self, obj):
        # Bot text is stored in pieces split around tool calls; joined back
        # the way the reply was streamed.
        return self._joined(obj, ChatMessageType.BOT, "\n\n", obj.assistant_text)


class UserSessionAnalyzeSerializer(serializers.ModelSerializer):
    session_id = serializers.CharField(source="session_key")
    history = serializers.SerializerMethodField()

    def get_history(self, obj):
        # UserSessionAnalyzeAPI's list endpoint prefetches history_set filtered
        # to is_harmful=False and ordered by created_at; chaining .filter()/
        # .order_by() here would bypass that cache and reintroduce a per-session
        # query. The single-session path (session_id query param) has no
        # prefetch, so fall back to a direct query there.
        if "history_set" in getattr(obj, "_prefetched_objects_cache", {}):
            return HistoryItemSerializer(obj.history_set.all(), many=True).data
        qs = (
            obj.history_set.filter(is_harmful=False)
            .order_by("created_at")
            .prefetch_related(turn_text_messages_prefetch())
        )
        return HistoryItemSerializer(qs, many=True).data

    class Meta:
        model = UserSession
        fields = ["session_id", "session_analyze", "history"]

class AnalysisFilterSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    analysis_keys = serializers.ListField(
        child=serializers.ChoiceField(choices=[
            "BRAIN_DOMINANCE",
            "MINDSET",
            "INTEGRATIVE_REASONING",
            "SELF_AWARENESS",
            "TONE_MIND",
            "Goals_Challenges"
        ]),
        required=False
    )
    
class AnalysisSerializer(serializers.ModelSerializer):
    class Meta:
        model = Analysis
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)

        raw = data.get("response2")
        acc = data.get("response")

        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception as e:
                logger.warning(
                    "[AnalysisSerializer] Error: %s\nRaw value: %r",
                    e,
                    raw,
                )
                raw = {}

        if isinstance(acc, str):
            try:
                acc = json.loads(acc)
            except Exception as e:
                logger.warning(
                    "[AnalysisSerializer] Error parsing accumulated: %s\nValue: %r",
                    e,
                    acc,
                )
                acc = {}

        return {
            "id": data["id"],
            "userId": data["user"],
            "analysisKey": ANALYSIS_MAP.get(data["name"]),
            "analysisType": analysis_type(data.get("source")),
            "displayName": data["name"],
            "createdAt": data["created_at"],
            "basePromptResult": raw,
            "accumulatedResult": acc,
        }
    

class UserManageSerializer(serializers.Serializer):
    ACTIONS = ("create", "update", "delete")

    action = serializers.ChoiceField(choices=ACTIONS)
    user_id = serializers.IntegerField(required=True)

    # Only user_id is required. The backend syncs users with just their id;
    # chat fills in username, email and name from the validated login on the
    # user's first session (get_or_create_user), so nothing else is needed.
    username = serializers.CharField(required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    password = serializers.CharField(required=False, allow_blank=True, write_only=True)
    token = serializers.CharField(required=False, allow_blank=True, write_only=True)
    

from rest_framework import serializers
from aiflow.models import UserProfile
from django.contrib.auth.models import User

class TraitFocusStatusSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(required=False)
    primary_trait_focus_complete = serializers.BooleanField(required=True)
    missing_trait_focus = serializers.ListField(
        child=serializers.CharField(),
        required=False
    )
    profile_completeness = serializers.IntegerField(required=False)
    question_mix= serializers.JSONField(required=False)

    def validate_user_id(self, value):
        user = User.objects.filter(id=value).first()
        if not user:
            raise serializers.ValidationError("User not found")
        return value

    def get_user(self, validated_data, request):
        user_id = validated_data.get("user_id")

        if user_id:
            return User.objects.get(id=user_id)

        if request.user and request.user.is_authenticated:
            return request.user

        raise serializers.ValidationError("user_id is required")

class KpiResultsSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(required=True)
    calculationDate = serializers.DateField(required=True)

    bilateralBrainFunctioning = serializers.JSONField(required=False, default=dict)
    integrativeReasoning = serializers.JSONField(required=False, default=dict)
    groundedMindset = serializers.JSONField(required=False, default=dict)
    evolvingAwareness = serializers.JSONField(required=False, default=dict)
    movementRest = serializers.JSONField(required=False, default=dict)
    neuroplasticityScore = serializers.JSONField(required=False, default=dict)

    def validate_user_id(self, value):
        if not User.objects.filter(id=value).exists():
            raise serializers.ValidationError("User not found")
        return value


class AnalysisByUserSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source="user.email", read_only=True)
    sessions = serializers.SerializerMethodField()

    class Meta:
        model = Analysis
        fields = (
            "id",
            "user",
            "name",
            "source",
            "numeric_score",
            "created_at",
            "response",
            "response2",
            "email",
            "sessions",
        )

    def get_sessions(self, obj):
        return sorted(
            session.session_key
            for session in obj.prefetched_sessions
        )

    def to_representation(self, instance):
        raw = instance.response2
        acc = instance.response

        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = {}

        if isinstance(acc, str):
            try:
                acc = json.loads(acc)
            except Exception:
                acc = {}

        return {
            "id": instance.id,
            "userId": instance.user_id,
            "email": instance.user.email,
            "analysisKey": ANALYSIS_MAP.get(instance.name),
            "analysisType": analysis_type(instance.source),
            "displayName": instance.name,
            "numericScore": instance.numeric_score,
            "createdAt": instance.created_at,
            "basePromptResult": raw,
            "accumulatedResult": acc,
            "sessions": self.get_sessions(instance),
        }


class SessionTopicsFilterSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(required=True)
    session_id = serializers.CharField(required=False, allow_blank=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    def validate_user_id(self, value):
        if not User.objects.filter(id=value).exists():
            raise serializers.ValidationError("User not found")
        return value


def classification_id(session_key, topic_id, subtopic_id=""):
    return "|".join((session_key or "", topic_id or "", subtopic_id or ""))


class SessionTopicSerializer(serializers.ModelSerializer):
    topic_label = serializers.SerializerMethodField()
    subtopic_label = serializers.SerializerMethodField()

    class Meta:
        model = SessionTopic
        fields = [
            "topic_id",
            "topic_label",
            "subtopic_id",
            "subtopic_label",
            "grouping",
            "confidence",
            "is_primary",
            "taxonomy_version",
        ]

    def get_topic_label(self, obj):
        topic = get_taxonomy().topic(obj.topic_id)
        return topic.label if topic else obj.topic_id

    def get_subtopic_label(self, obj):
        if not obj.subtopic_id:
            return None
        subtopic = get_taxonomy().subtopic(obj.subtopic_id)
        return subtopic.label if subtopic else obj.subtopic_id

    def to_representation(self, instance):
        data = super().to_representation(instance)
        session = self.context.get("session") or instance.session
        subtopic_id = instance.subtopic_id or ""
        data.update({
            "Taxonomy_Classification_ID": classification_id(
                session.session_key, instance.topic_id, subtopic_id
            ),
            "Taxonomy_Topic": data["topic_label"],
            "Taxonomy_TopicCode": instance.topic_id,
            "Taxonomy_Subtopic": data["subtopic_label"],
            "Taxonomy_SubtopicCode": subtopic_id,
            "Taxonomy_TopicConfidence": data["confidence"],
            "Taxonomy_SessionID": session.session_key,
            "Taxonomy_UserID": session.user_id,
        })
        return data


class SessionTopicsSerializer(serializers.ModelSerializer):
    session_id = serializers.CharField(source="session_key")
    topics = serializers.SerializerMethodField()

    class Meta:
        model = UserSession
        fields = ["session_id", "created_at", "topics"]

    def get_topics(self, obj):
        # Ordering is baked into the Prefetch queryset in SessionTopicsAPI.get;
        # chaining .order_by() here would bypass the prefetch cache and
        # reintroduce a per-session query.
        return SessionTopicSerializer(
            obj.topics.all(),
            many=True,
            context={**self.context, "session": obj},
        ).data


class SmartEventFilterSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(required=True)
    session_id = serializers.CharField(required=False, allow_blank=False)
    status = serializers.ChoiceField(choices=EventStatus.choices, required=False)
    event_type = serializers.CharField(required=False, allow_blank=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    def validate_user_id(self, value):
        if not User.objects.filter(id=value).exists():
            raise serializers.ValidationError("User not found")
        return value


class UserEntityMemoryFilterSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(required=True)

    def validate_user_id(self, value):
        if not User.objects.filter(id=value).exists():
            raise serializers.ValidationError("User not found")
        return value


class SmartEventUserDataSerializer(serializers.Serializer):
    """Same output as SmartEventSerializer, from user_data.smart_event_view()."""
    id = serializers.CharField()
    event_type = serializers.CharField()
    status = serializers.CharField()
    session_id = serializers.CharField(allow_null=True)
    execute_at = serializers.DateTimeField(allow_null=True)
    priority = serializers.IntegerField(allow_null=True)
    payload = serializers.JSONField()
    metadata = serializers.JSONField()
    retry_count = serializers.IntegerField(allow_null=True)
    last_error = serializers.CharField(allow_null=True)
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class SmartEventSerializer(serializers.ModelSerializer):
    session_id = serializers.CharField(source="session.session_key", default=None, read_only=True)

    class Meta:
        model = SmartEvent
        fields = [
            "id",
            "event_type",
            "status",
            "session_id",
            "execute_at",
            "priority",
            "payload",
            "metadata",
            "retry_count",
            "last_error",
            "created_at",
            "updated_at",
        ]