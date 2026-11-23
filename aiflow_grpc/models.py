from django.contrib.auth.models import User
from django.core.validators import FileExtensionValidator
from django.db import models
from django.core.validators import MaxValueValidator
from django.utils.timezone import now
from pgvector.django import HnswIndex, VectorField, IvfflatIndex
import uuid
from django.utils import timezone

from aiflow.text_limits import SESSION_SUMMARY_MAX_LENGTH

class UserMindState(models.TextChoices):
    PRAGMATIC = "pragmatic", "Pragmatic"
    EMOTIONAL = "emotional", "Emotional"
    NATURAL = "natural", "Natural"

class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')

    timezone = models.CharField(
        max_length=64,
        default="UTC",
        help_text="IANA timezone, e.g. Asia/Dubai or Europe/Paris"
    )
    
    finished_assessment = models.BooleanField(default=False)
    activities = models.ManyToManyField("Activity", through="UserActivity", related_name="users")

    goal_challenges = models.JSONField(default=dict)
    goal_challenges_updated_at = models.DateTimeField( null=True, blank=True)
    
    user_mind_state = models.CharField(max_length=50,choices=UserMindState.choices,null=True,blank=True)
    user_mind_evidence = models.CharField(null=True, blank=True,max_length=2000)
    user_mind_history = models.JSONField(null=True, blank=True, default=list)

    primary_trait_focus_complete = models.BooleanField( default=False, help_text="Equivalent to shouldGetPrimaryTraitFocus from CFS")

    llm_trait_focus_complete = models.BooleanField(default=False,help_text="trait focus agent complete")
    
    trait_focus= models.JSONField(null=True, blank=True, default=list)
    missing_trait_focus= models.JSONField(null=True, blank=True, default=list)
    conclusion= models.CharField(null=True, blank=True,max_length=2000)

    profile_completeness = models.PositiveIntegerField(default=0)
    question_mix= models.JSONField(null=True, blank=True, default=list)

    initial_synthesis_offered_at = models.DateTimeField(
        null=True, blank=True,
        help_text="When KAION first offered the user its early picture of them (Orchestration §6).",
    )

class Activity(models.Model):
    activity_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=50)
    description = models.TextField(null=True, blank=True)
    steps = models.JSONField(null=True, default=list, blank=True)  

    priority = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["priority", "created_at"]

    def __str__(self):
        return f"{self.name} (Priority {self.priority})"
    
class UserActivity(models.Model):

    profile = models.ForeignKey(UserProfile, on_delete=models.CASCADE)
    activity = models.ForeignKey(Activity, on_delete=models.CASCADE, related_name="user_activities")

    active = models.BooleanField(default=True)
    priority = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField( default=now)  

    class Meta:
        unique_together = ('profile', 'activity')
        ordering = ['priority']

    def __str__(self):
        return f"{self.activity.name} (P{self.priority}) for {self.profile.user.username}"

class Question(models.Model):
    question_id = models.AutoField(primary_key=True)
    embedding = VectorField(dimensions=1536,null=True)

    question_text = models.CharField(max_length=1000)
    test_type=models.CharField(null=True, blank=True,max_length=1000)
    dimension=  models.CharField(null=True, blank=True,max_length=1000)
    facet=  models.CharField(null=True, blank=True,max_length=1000)
    answers = models.JSONField(default=list)

    voice = models.FileField(null=True, blank=True, upload_to='voices/')

    class Meta:
        indexes = [
            IvfflatIndex(
                name='question_index',
                fields=['embedding'],
                lists=10,
                opclasses=['vector_l2_ops']
            )
        ]

    def __str__(self):
        return f"Question: {self.question_text}, Options: {self.answers}"

class AnalysisSource(models.TextChoices):
    DAILY = "daily", "Daily cron (batch)"
    SESSION = "session", "Session close"


class Analysis(models.Model):
    user = models.ForeignKey(User,on_delete=models.CASCADE,related_name="analyses",null=True,blank=True,default=None,)
    name = models.CharField(max_length=50)
    source = models.CharField(
        max_length=10,
        choices=AnalysisSource.choices,
        default=AnalysisSource.DAILY,
        db_index=True,
        help_text="daily = nightly batch cron over all the day's sessions; "
                  "session = run once for a single session when it closes.",
    )
    response = models.JSONField(null=True, blank=True, default=dict)
    response2 = models.CharField(null=True, blank=True)

    numeric_score = models.FloatField(
        null=True, blank=True,
        help_text="Numeric KPI score written by the nightly analysis cron (0-100)."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        indexes = [
            models.Index(
                fields=['user', 'name', '-created_at'],
                name='analysis_user_name_created_idx'
            ),
        ]

    def __str__(self):
        return f"{self.name} - user {self.user_id}"
    
class SessionStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    INACTIVE = "disactive", "Disactive"
    FINISHED = "finished", "Finished"
    ARCHIVE = "archive", "Archive"
    
class UserSession(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='sessions')
    session_key = models.CharField(max_length=40, unique=True)
    client_time_context = models.JSONField(null=True, blank=True)
    last_interaction = models.DateTimeField(null=True, blank=True)
    idle_session = models.BooleanField(default=False)  
    
    tolal_tokens_count=models.PositiveIntegerField(null=True, blank=True,default=0)
    tolal_tokens_input=models.PositiveIntegerField(null=True, blank=True,default=0)
    tolal_tokens_output=models.PositiveIntegerField(null=True, blank=True,default=0)

    session_summary = models.CharField(
        max_length=SESSION_SUMMARY_MAX_LENGTH,
        null=True,
        blank=True,
    )
    session_analyze=models.JSONField(null=True, blank=True,default=dict)
    session_synthesis = models.JSONField(
        null=True, blank=True, default=dict,
        help_text="Session-end user-model update: facts, observations, hypotheses, validations, "
                  "rejections, goal changes, progress, open loops.",
    )
    session_metadata = models.JSONField(
        null=True, blank=True, default=dict,
        help_text="Per-session decisions kept for later review, such as the opening decision and its scores.",
    )
    prompt_reduction = models.JSONField(
        null=True, blank=True, default=dict,
        help_text="Set only when the session prompt was cut to fit the token limit: how many tokens "
                  "were removed, which data types were cut, and each reduction step.",
    )
    analyses = models.ManyToManyField(Analysis, related_name='sessions', blank=True)
    is_analyses=models.BooleanField(default=False)
    # Set by the session-close analysis; is_analyses stays for the nightly cron.
    is_session_analyses = models.BooleanField(default=False)
    is_ready_for_analysis = models.BooleanField(default=False)
    status = models.CharField(max_length=15,choices=SessionStatus.choices,default=SessionStatus.ACTIVE)
    total_user_audio_length=models.PositiveIntegerField(null=True, blank=True,default=0)

    num_last_question=models.PositiveIntegerField(null=True, blank=True,default=0)

    analysis_model= models.CharField(max_length=100,null=True,blank=True)
    transcript_model = models.CharField(max_length=100,null=True,blank=True)
    realtime_model = models.CharField(max_length=100,null=True,blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    disactivate_at= models.DateTimeField(null=True, blank=True)
    expired_at = models.DateTimeField(null=True, blank=True)
    duration = models.DurationField(null=True, blank=True)
    real_duration = models.DurationField(null=True, blank=True)

    class Meta:
        permissions = [
            ("view_user_engagement", "Can view the user engagement admin dashboard"),
        ]

    def __str__(self):
        return f"Session {self.session_key} for {self.user.username}"



class EventStatus(models.TextChoices):
    CREATED = "created"
    SCHEDULED = "scheduled"
    PENDING = "pending"
    PROCESSING = "processing"
    WAITING_EXTERNAL = "waiting_external"
    RETRYING = "retrying"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"
    CANCELLED = "cancelled"
    EXPIRED = "expired"

class SmartEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    event_type = models.CharField(max_length=120, db_index=True)
    status = models.CharField(max_length=30,choices=EventStatus.choices,default=EventStatus.CREATED,db_index=True)
    user = models.ForeignKey("auth.User",on_delete=models.CASCADE,related_name="smart_events",db_index=True)
    session = models.ForeignKey(
        "UserSession",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="smart_events",
        db_index=True
    )

    execute_at = models.DateTimeField(default=timezone.now, db_index=True)
    priority = models.IntegerField(default=5, db_index=True)
    payload = models.JSONField(default=dict)

    retry_count = models.IntegerField(default=0)
    max_retries = models.IntegerField(default=5)

    
    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by = models.CharField(max_length=100, null=True, blank=True)

    last_error = models.TextField(null=True, blank=True)

    parent_event = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="child_events"
    )

    metadata = models.JSONField(default=dict)

    # What followed, and the label that links a repeating plan. Nullable so
    # rows written before Phase 3 stay empty. Off SmartEventSerializer.
    outcome = models.TextField(null=True, blank=True)
    recurrence_key = models.CharField(
        max_length=80,
        null=True,
        blank=True,
        db_index=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "status"]),
            models.Index(fields=["session", "status"]),
            models.Index(fields=["status", "execute_at"]),
            models.Index(fields=["event_type", "status"]),
        ]

    def __str__(self):
        return f"{self.event_type} | user={self.user_id} | {self.status}"
    
class Answer(models.Model):

    ANSWER_TYPE_CHOICES = [
        ("question", "Question"),
        ("session", "Session"),
    ]
    question = models.ForeignKey(Question, on_delete=models.CASCADE)
    session = models.ForeignKey(UserSession,null=True, blank=True, on_delete=models.CASCADE)

    # Option B: the specific sub-statement (inside Question.answers) this row
    # answers. Null for ENNEAGRAM (forced-choice, scored at group level) and for
    # conversation-level batch scores.
    sub_question_id = models.IntegerField(null=True, blank=True)

    user_answer_text = models.CharField(max_length=2000,null=True, blank=True,)
    answer_text = models.CharField(max_length=2000,null=True, blank=True,)
    answer_key = models.CharField(max_length=200,null=True, blank=True,)
    scores = models.JSONField(null=True, blank=True)
    answer_type = models.CharField(
        max_length=20,
        choices=ANSWER_TYPE_CHOICES,
        default="question",
    )

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    answerd = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=now)

    score = models.BooleanField(default=False)

    def __str__(self):
        return f"Answer: {self.answer_text}, Option: {self.answer_key}"

class TopicCategory(models.TextChoices):
    PROFESSIONAL = "professional", "Professional"
    PRIVATE = "private", "Private"
    PERSONAL = "personal", "Personal"
    ABSTRACT = "abstract", "Abstract"
    MISCELLANEOUS = "miscellaneous", "Miscellaneous"
    OTHER = "other", "Other"

class History(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True)
    session = models.ForeignKey(UserSession, on_delete=models.CASCADE, null=True, blank=True)

    answer = models.ForeignKey(
        Answer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="histories"
    )
    guardrail = models.ForeignKey(
        "Guardrail",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="histories"
    )

    embedding = VectorField(dimensions=1536,null=True)
    topic_category = models.CharField(
        max_length=20, choices=TopicCategory.choices,
        null=True, blank=True, db_index=True,
        help_text="Coarse grouping for the turn, backfilled from the session's classification."
    )

    user_text = models.TextField()
    assistant_text = models.TextField()

    user_audio = models.BinaryField(null=True, blank=True)
    assistant_audio = models.BinaryField(null=True, blank=True)

    user_audio_url = models.TextField(null=True, blank=True)
    assistant_audio_url = models.TextField(null=True, blank=True)

    # Provider item ids of the user audio items that make up user_text, in commit order.
    user_item_ids = models.JSONField(null=True, blank=True)
    # provider | pending | failed | empty | offline. NULL on rows saved before this field.
    transcript_status = models.CharField(max_length=16, null=True, blank=True)

    user_audio_length= models.PositiveIntegerField(null=True, blank=True,default=0)
    recommendation_result=models.JSONField(null=True, blank=True,default=dict)
    agent_name=models.TextField(null=True, blank=True)

    is_harmful= models.BooleanField(default=False)

    start_gettoknowyou= models.BooleanField(default=False)
    finish_gettoknowyou= models.BooleanField(default=False)

    is_gettoknowyou= models.BooleanField(default=False)

    is_emotion_prompt= models.BooleanField(default=False)
    emotion_class_prompted= models.CharField(max_length=20, null=True, blank=True)

    tokens_count=models.PositiveIntegerField(null=True, blank=True,default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            IvfflatIndex(
                name='history_index',
                fields=['embedding'],
                lists=10,
                opclasses=['vector_cosine_ops']
            )
        ]
        
    def __str__(self):
        return f"Q: {self.user_text[:30]}... | User: {self.user} | Session: {self.session.session_key}"

class ChatMessageType(models.TextChoices):
    USER = "user", "User message"
    BOT = "bot", "Bot message"
    TOOL = "tool", "Tool message"
    ERROR = "error", "Error message"


class ChatMessage(models.Model):
    """One step of a conversation, in the order it happened: what the user
    wrote, each piece of the bot's reply, each tool call and each error.

    History stays the per-turn record the rest of the app reads (resume,
    search, analysis); these rows add the full step-by-step view. Sessions
    from before this table have History rows only."""

    session = models.ForeignKey(UserSession, on_delete=models.CASCADE, related_name="messages")
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True)
    history = models.ForeignKey(
        History, on_delete=models.SET_NULL, null=True, blank=True, related_name="messages",
        help_text="The turn (History row) this step belongs to; empty for errors outside a turn.",
    )
    turn_id = models.PositiveIntegerField(null=True, blank=True)
    position = models.PositiveIntegerField(default=0, help_text="Order of the step within its turn.")

    message_type = models.CharField(max_length=10, choices=ChatMessageType.choices, db_index=True)
    content = models.TextField(blank=True, default="")

    tool_name = models.CharField(max_length=100, blank=True, default="")
    tool_call_id = models.CharField(max_length=100, blank=True, default="")
    tool_input = models.JSONField(null=True, blank=True)
    tool_output = models.JSONField(null=True, blank=True)

    error_code = models.CharField(max_length=50, blank=True, default="")
    metadata = models.JSONField(default=dict, blank=True)

    # When the step started (not when it was saved): a turn's steps are
    # written together when it ends.
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["created_at", "position", "id"]
        indexes = [
            models.Index(fields=["session", "created_at"], name="chat_message_session_idx"),
        ]

    def __str__(self):
        return f"{self.message_type} | session {self.session_id} | {self.content[:40]}"


class TopicFeeling(models.TextChoices):
    POSITIVE = "positive", "Positive"
    NEGATIVE = "negative", "Negative"
    NEUTRAL = "neutral", "Neutral"
    MIXED = "mixed", "Mixed"


class SessionTopic(models.Model):
    session = models.ForeignKey(UserSession, on_delete=models.CASCADE, related_name="topics")

    topic_id = models.CharField(max_length=64, db_index=True)
    # Empty string rather than NULL: Postgres treats NULLs as distinct, which
    # would let the unique constraint below accept duplicate topic-only rows.
    subtopic_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    grouping = models.CharField(max_length=32, db_index=True)

    confidence = models.FloatField()
    is_primary = models.BooleanField(default=False)
    taxonomy_version = models.CharField(max_length=16)
    feeling = models.CharField(
        max_length=16,
        blank=True,
        default="",
        choices=TopicFeeling.choices,
    )
    outcome_note = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["session", "topic_id", "subtopic_id"],
                name="session_topic_unique",
            )
        ]

    def __str__(self):
        label = self.subtopic_id or self.topic_id
        return f"{label} | session {self.session_id}"

class Log(models.Model):
    history = models.ForeignKey('History', on_delete=models.CASCADE, related_name='logs', null=True, blank=True)
    session = models.ForeignKey('UserSession', on_delete=models.CASCADE, related_name='logs', null=True, blank=True)

    input_data = models.JSONField(null=True, blank=True)
    log_type = models.CharField(max_length=50)
    name = models.CharField(max_length=100)
    value = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    # class Meta:
    #     constraints = [
    #         CheckConstraint(
    #             check=Q(history__isnull=False) | Q(session__isnull=False),
    #             name="log_history_or_session_not_null"
    #         )
    #     ]

class UserEntityMemory(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    entities = models.JSONField(default=dict) 
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return str(self.entities)

class AppConfigVariable(models.Model):
    key = models.CharField(max_length=100, unique=True)
    value = models.CharField(max_length=2000, null=True, blank=True)
    description = models.CharField(max_length=500, null=True, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Environment Variable"
        verbose_name_plural = "Environment Variables"

    def __str__(self):
        return f"{self.key} = {self.value}"

class KpiResult(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="kpi_results")
    calculation_date = models.DateField()

    bilateral_brain_functioning = models.JSONField(default=dict, blank=True)
    integrative_reasoning = models.JSONField(default=dict, blank=True)
    grounded_mindset = models.JSONField(default=dict, blank=True)
    evolving_awareness = models.JSONField(default=dict, blank=True)
    movement_rest = models.JSONField(default=dict, blank=True)
    neuroplasticity_score = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-calculation_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "calculation_date"],
                name="kpi_result_user_calculation_date_unique",
            )
        ]

    def __str__(self):
        return f"KPI results for user {self.user_id} on {self.calculation_date}"


class KpiFeedback(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="kpi_feedback")
    session = models.ForeignKey(UserSession, on_delete=models.CASCADE, related_name="kpi_feedback")
    kpi_result = models.ForeignKey(
        KpiResult,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="feedback_entries",
    )
    kpi_dimension = models.CharField(max_length=100, blank=True)
    agreement = models.CharField(max_length=30)
    feedback = models.TextField()
    requested_change = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"KPI feedback for user {self.user_id} on {self.created_at}"


class UserDataType(models.TextChoices):
    ENTITY_MEMORY = "entity_memory", "Entity memory"
    KPI_RESULT = "kpi_result", "KPI result"
    GOAL_CHALLENGE = "goal_challenge", "Goal / challenge"
    SMART_EVENT = "smart_event", "Smart event"
    # Written by the session-end synthesis (Conversation Orchestration §13).
    GOAL_STATE = "goal_state", "Goal (Point A → Point B)"
    OBSERVATION = "observation", "Observed pattern"
    HYPOTHESIS = "hypothesis", "Working hypothesis"
    OPEN_LOOP = "open_loop", "Open loop"


class UserDataSource(models.TextChoices):
    MEMORY_EXTRACTOR = "memory_extractor", "Memory extractor (conversation)"
    KPI_BACKEND = "kpi_backend", "KPI backend API"
    GOALS_AGENT = "goals_agent", "Long-term goals agent"
    SMART_EVENT = "smart_event", "Smart event system"
    USER_EDIT = "user_edit", "User edit"
    SESSION_SYNTHESIS = "session_synthesis", "Session-end synthesis"
    PROFILING_SERVICE = "profiling_service", "Profiling service"


class UserModelLayer(models.TextChoices):
    """The four input layers of the user model (Orchestration §2)."""
    SELF_REPORTED = "self_reported", "Self-reported"
    CONTEXTUAL = "contextual", "Contextual"
    PROFILING = "profiling", "Profiling"
    OBJECTIVE = "objective", "Objective / behavioral"


class EvidenceStatus(models.TextChoices):
    """How far an item may be trusted (Orchestration §3 / §15). Kept apart
    from the source: a profiling-derived item can be strong internally and
    still unconfirmed by the user."""
    CONFIRMED = "confirmed", "Confirmed by the user"
    SUPPORTED = "supported", "Supported by several signals"
    HYPOTHESIS = "hypothesis", "Working hypothesis"
    REJECTED = "rejected", "Contradicted / rejected"
    UNKNOWN = "unknown", "Unknown / insufficient data"


class UserDataActor(models.TextChoices):
    SYSTEM = "system", "System"
    USER = "user", "User"
    ADMIN = "admin", "Admin"


class UserDataChangeType(models.TextChoices):
    CREATED = "created", "Created"
    UPDATED = "updated", "Updated"
    ARCHIVED = "archived", "Archived (removed from source)"
    RESTORED = "restored", "Restored"


class UserData(models.Model):
    """Unified, user-scoped view of the user's data: one row per item (an
    entity fact, a KPI calculation date, a goals/challenges category, a smart
    event). The source tables stay the source of truth; this row mirrors them
    and every value it ever had is kept in UserDataVersion. Rows are archived
    (is_active=False), never deleted, so feedback and history survive."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_data")
    data_type = models.CharField(max_length=30, choices=UserDataType.choices, db_index=True)
    key = models.CharField(
        max_length=255,
        help_text="Identity within the type: an entity path (professional.job), a KPI date, "
                  "a goals category (goals.explicitGoals) or a smart event id.",
    )
    value = models.JSONField(null=True, blank=True)

    source = models.CharField(max_length=30, choices=UserDataSource.choices)
    source_ref = models.CharField(
        max_length=255, blank=True, default="",
        help_text="Record this value was mirrored from, e.g. KpiResult:12.",
    )
    session = models.ForeignKey(
        UserSession, on_delete=models.SET_NULL, null=True, blank=True, related_name="user_data",
    )
    last_changed_by = models.CharField(
        max_length=10, choices=UserDataActor.choices, default=UserDataActor.SYSTEM,
    )

    version = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True, db_index=True)

    layer = models.CharField(
        max_length=20, choices=UserModelLayer.choices, blank=True, default="",
    )
    evidence_status = models.CharField(
        max_length=20, choices=EvidenceStatus.choices, default=EvidenceStatus.UNKNOWN, db_index=True,
    )
    confidence = models.FloatField(
        null=True, blank=True, help_text="0–1. How sure we are that the value is true.",
    )
    half_life_days = models.FloatField(
        null=True, blank=True,
        help_text="How fast the item loses relevance (a meeting tomorrow decays fast, a life goal slowly). "
                  "Empty means no decay.",
    )
    aspect_status = models.JSONField(
        default=dict, blank=True,
        help_text="Evidence status per part of a list value, e.g. one goal title inside goals.explicitGoals.",
    )
    status_changed_at = models.DateTimeField(null=True, blank=True)
    source_meta = models.JSONField(
        default=dict, blank=True,
        help_text="Bookkeeping copied from the source row (a smart event's priority, retries, last error, "
                  "metadata and own timestamps), so the APIs can answer from UserData. Not versioned.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User data"
        verbose_name_plural = "User data"
        ordering = ["user_id", "data_type", "key"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "data_type", "key"],
                name="user_data_user_type_key_unique",
            )
        ]
        indexes = [
            models.Index(fields=["user", "data_type", "is_active"], name="user_data_user_type_idx"),
        ]

    def __str__(self):
        return f"{self.data_type}:{self.key} (user {self.user_id}, v{self.version})"


class PromptPriorityKind(models.TextChoices):
    ENTITY = "entity", "Entity fact"
    ITEM = "item", "User model item"
    BLOCK = "block", "Profile block"


class PromptPrioritySection(models.TextChoices):
    ANY = "", "Any section"
    VALIDATED = "validated", "Validated"
    PROVISIONAL = "provisional", "Provisional"
    PROFILE = "profile", "Profile tendencies"
    OPEN_LOOPS = "open_loops", "Open loops"
    UNKNOWN = "unknown", "Unknown (gaps)"


class UserDataDefinition(models.Model):
    """What one kind of user data is, the same for every user: a
    description, metadata (tier, decay, layer, sensitivity…) and its prompt
    priority. When the realtime prompt is over its token limit, the lowest
    priorities are left out first (core/managers/prompt_priority.py).

    Filled from the entity schema and the user-model types by
    `manage.py sync_user_data_definitions` (also run by migration 0120); a
    sync adds what is missing and refreshes metadata, never the description
    or the priority someone edited."""

    kind = models.CharField(max_length=10, choices=PromptPriorityKind.choices)
    section = models.CharField(
        max_length=20, choices=PromptPrioritySection.choices, blank=True, default="",
        help_text="User model items only: the section the definition applies to (empty: any).",
    )
    match = models.CharField(
        max_length=120,
        help_text="Entity: a path or its category (professional.job, current, health.*). "
                  "Item: a type (goal_state, observation, hypothesis, open_loop, goal_challenge, gap), "
                  "a domain (strength, objective_link, profile_trait) or a key (profile_*). "
                  "Block: measured_profile, enneagram or insight_guidance. "
                  "A trailing * matches any continuation; the most specific definition wins.",
    )
    description = models.TextField(blank=True, default="", help_text="What this data is and how KAION uses it.")
    metadata = models.JSONField(
        default=dict, blank=True,
        help_text="Tier, half-life, layer, sensitivity, where it comes from. Refreshed by the sync.",
    )
    priority = models.PositiveSmallIntegerField(
        validators=[MaxValueValidator(100)],
        help_text="0–100, higher stays longer in the prompt. Entities and blocks use it as is; a user "
                  "model item uses it as its base, ±5 for certainty and up to −10 as it ages.",
    )
    is_active = models.BooleanField(default=True, help_text="Off: the code default applies.")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User data definition"
        ordering = ["kind", "section", "match"]
        constraints = [
            models.UniqueConstraint(fields=["kind", "section", "match"], name="user_data_definition_unique"),
        ]

    def __str__(self):
        where = f"{self.section}/" if self.section else ""
        return f"{self.kind}:{where}{self.match} → {self.priority}"


class UserDataVersion(models.Model):
    """Append-only history: one row per version of a UserData item, including
    the first. Never updated or deleted."""

    user_data = models.ForeignKey(UserData, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    value = models.JSONField(null=True, blank=True)

    change_type = models.CharField(max_length=20, choices=UserDataChangeType.choices)
    changed_by = models.CharField(max_length=10, choices=UserDataActor.choices)
    source = models.CharField(max_length=30, choices=UserDataSource.choices)
    source_ref = models.CharField(max_length=255, blank=True, default="")
    evidence_status = models.CharField(max_length=20, choices=EvidenceStatus.choices, blank=True, default="")
    reason = models.TextField(blank=True, default="")
    session = models.ForeignKey(
        UserSession, on_delete=models.SET_NULL, null=True, blank=True, related_name="user_data_versions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["user_data", "version"],
                name="user_data_version_unique",
            )
        ]

    def __str__(self):
        return f"{self.user_data_id} v{self.version} ({self.change_type})"


class EvidenceStance(models.TextChoices):
    SUPPORTS = "supports", "Supports"
    CONTRADICTS = "contradicts", "Contradicts"


class UserDataEvidence(models.Model):
    """The user's own words behind a conclusion (an observation, hypothesis or
    goal): a verbatim quote and the turn it was said in. Accumulates across
    sessions, so it shows when a pattern first appeared and how often."""

    user_data = models.ForeignKey(UserData, on_delete=models.CASCADE, related_name="evidence")
    history = models.ForeignKey(
        History, on_delete=models.SET_NULL, null=True, blank=True, related_name="user_data_evidence",
    )
    session = models.ForeignKey(
        UserSession, on_delete=models.SET_NULL, null=True, blank=True, related_name="user_data_evidence",
    )
    quote = models.TextField(help_text="The user's words, verbatim, as found in the turn.")
    stance = models.CharField(max_length=12, choices=EvidenceStance.choices, default=EvidenceStance.SUPPORTS)
    # Taxonomy topic the pattern showed up in this time (aiflow/taxonomy).
    topic_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    subtopic_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user_data", "-created_at"], name="user_data_evidence_idx"),
        ]

    def __str__(self):
        return f"evidence for {self.user_data_id}: {self.quote[:40]}"


class UserDataFeedbackType(models.TextChoices):
    AGREE = "agree", "Agree"
    PARTIALLY_AGREE = "partially_agree", "Partially agree"
    DISAGREE = "disagree", "Disagree"
    UNSURE = "unsure", "Unsure"
    CORRECTION = "correction", "Correction"
    REMOVE = "remove", "Remove request"


class UserDataFeedbackChannel(models.TextChoices):
    AGENT_TOOL = "agent_tool", "Agent (conversation)"
    KPI_FEEDBACK_TOOL = "kpi_feedback_tool", "Agent KPI feedback"
    ADMIN = "admin", "Admin"


class UserDataFeedbackStatus(models.TextChoices):
    NEW = "new", "New"
    APPLIED = "applied", "Applied"
    REVIEWED = "reviewed", "Reviewed"
    REJECTED = "rejected", "Rejected"


class UserDataFeedback(models.Model):
    """What the user said about one UserData item. Keeps the version and value
    the user was reacting to, so it stays readable after the item changes.
    A user edit is also logged here, with status applied and the version it
    produced."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="user_data_feedback")
    user_data = models.ForeignKey(UserData, on_delete=models.CASCADE, related_name="feedback")
    data_version = models.PositiveIntegerField(help_text="Version the user was reacting to.")
    value_snapshot = models.JSONField(null=True, blank=True)

    feedback_type = models.CharField(max_length=20, choices=UserDataFeedbackType.choices)
    aspect = models.CharField(
        max_length=255, blank=True, default="",
        help_text="Which part of the item, e.g. a KPI dimension or a goal title.",
    )
    comment = models.TextField(blank=True, default="")
    suggested_value = models.JSONField(null=True, blank=True)

    channel = models.CharField(max_length=20, choices=UserDataFeedbackChannel.choices)
    session = models.ForeignKey(
        UserSession, on_delete=models.SET_NULL, null=True, blank=True, related_name="user_data_feedback",
    )

    status = models.CharField(
        max_length=10, choices=UserDataFeedbackStatus.choices, default=UserDataFeedbackStatus.NEW,
        db_index=True,
    )
    resulting_version = models.PositiveIntegerField(
        null=True, blank=True, help_text="Version created when the feedback was applied.",
    )
    reviewed_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "User data feedback"
        verbose_name_plural = "User data feedback"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.feedback_type} on {self.user_data_id} by user {self.user_id}"


class DailySummary(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="daily_summaries")
    date = models.DateField(default=now)
    summary_text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "date")  
        ordering = ["-date"]

    def __str__(self):
        return f"Daily summary for {self.user.username} on {self.date}"
    
class Recommendation(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    session = models.ForeignKey(UserSession, null=True, blank=True, on_delete=models.CASCADE)

    type = models.CharField(max_length=50)
    input_data = models.JSONField()

    output_data = models.JSONField()
    selected_items = models.JSONField(default=list)

    reasoning = models.TextField(null=True, blank=True)

    insights = models.JSONField(default=dict)
    applied = models.BooleanField(default=False)
    applied_at = models.DateTimeField(null=True, blank=True)

    applied_changes = models.JSONField(default=dict)

    meta = models.JSONField(default=dict)

    created_at = models.DateTimeField(auto_now_add=True)

class Guardrail(models.Model):
    index = models.PositiveIntegerField()

    guardrail_id = models.CharField(
        max_length=50,
        unique=True
    )

    category = models.CharField(max_length=100)
    subcategory = models.CharField(max_length=100)

    rule = models.TextField()

    scope = models.CharField(max_length=50)
    action = models.CharField(max_length=50)

    risk_score = models.PositiveIntegerField(default=0)

    example = models.TextField(blank=True, null=True)

    # Soft-delete flag. Retired rules stay in the DB (so History links and logs
    # survive) but are excluded from the live flow. Never hard-delete a Guardrail.
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["index"]
        verbose_name = "Guardrail"
        verbose_name_plural = "Guardrails"

    def __str__(self):
        return f"{self.guardrail_id} - {self.rule}"
    
class TokenUsage(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    stage = models.CharField(
        max_length=100,
        help_text="Processing stage name, e.g. Retrieval, Planning, Final Response"
    )

    model_name = models.CharField(
        max_length=100,
        help_text="LLM model name"
    )

    input_tokens = models.PositiveIntegerField(
        default=0
    )

    output_tokens = models.PositiveIntegerField(
        default=0
    )

    total_tokens = models.PositiveIntegerField(
        default=0
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    class Meta:
        db_table = "token_usage"
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["stage"]),
            models.Index(fields=["model_name"]),
        ]

    def save(self, *args, **kwargs):
        self.total_tokens = self.input_tokens + self.output_tokens
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.stage} - {self.model_name} ({self.total_tokens} tokens)"

class Game(models.Model):
    game_index = models.PositiveIntegerField(unique=True, db_index=True)

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    link = models.URLField(max_length=1000, blank=True, null=True)
    platforms = models.CharField(max_length=255, blank=True, null=True)
    recommended_for = models.TextField(blank=True, null=True)
    may_help_with = models.TextField(blank=True, null=True)
    cognitive_skills = models.TextField(blank=True, null=True)

    game_key = models.CharField(max_length=255, blank=True, null=True, db_index=True)
    json_skills = models.JSONField(default=list, blank=True)
    image_icon = models.URLField(max_length=1000, blank=True, null=True)
    title_en = models.CharField(max_length=255, blank=True, null=True)
    title_es = models.CharField(max_length=255, blank=True, null=True)
    description_en = models.TextField(blank=True, null=True)
    description_es = models.TextField(blank=True, null=True)

    embedding = VectorField(dimensions=1536, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "games"
        ordering = ["game_index"]

        indexes = [
            IvfflatIndex(
                name="game_embedding_index",
                fields=["embedding"],
                lists=10,
                opclasses=["vector_l2_ops"],
            ),
        ]

    def __str__(self):
        return f"{self.game_index} - {self.title}"

class RagDocumentStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    PROCESSING = "processing", "Processing"
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"

class RagDocument(models.Model):
    """A PDF in the knowledge base. Its text lives in RagChunk rows."""

    title = models.CharField(max_length=255)
    file = models.FileField(
        upload_to="rag_documents/",
        validators=[FileExtensionValidator(allowed_extensions=["pdf"])],
    )
    # sha256 of the PDF bytes; the admin rejects a second upload of the same file.
    content_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)

    status = models.CharField(
        max_length=20,
        choices=RagDocumentStatus.choices,
        default=RagDocumentStatus.PENDING,
        db_index=True,
    )
    error_message = models.TextField(blank=True, default="")
    chunk_count = models.PositiveIntegerField(default=0)

    processed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "rag_documents"
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

class RagChunk(models.Model):
    document = models.ForeignKey(RagDocument, on_delete=models.CASCADE, related_name="chunks")
    chunk_index = models.PositiveIntegerField()
    page_number = models.PositiveIntegerField(null=True, blank=True)
    content = models.TextField()
    embedding = VectorField(dimensions=1536)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "rag_chunks"
        ordering = ["document", "chunk_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["document", "chunk_index"],
                name="rag_chunk_document_index_unique",
            ),
        ]
        indexes = [
            # HNSW (unlike IVFFlat) keeps its recall when rows arrive after the
            # index is built, which is how documents are added.
            HnswIndex(
                name="rag_chunk_embedding_index",
                fields=["embedding"],
                m=16,
                ef_construction=64,
                opclasses=["vector_cosine_ops"],
            ),
        ]

    def __str__(self):
        return f"{self.document_id}#{self.chunk_index}"

class Emotion(models.Model):
    EMOTION_TYPES = [
        ("Happy", "Happy"),
        ("Sad", "Sad"),
        ("Angry", "Angry"),
        ("Fear", "Fear"),
        ("Surprise", "Surprise"),
        ("Disgust", "Disgust"),
        ("Neutral", "Neutral"),
    ]

    EMOTION_CLASSES = [
        ("positive", "Positive"),
        ("negative", "Negative"),
        ("neutral", "Neutral"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="emotions")
    session = models.ForeignKey(UserSession, on_delete=models.CASCADE, related_name="emotions")

    source = models.CharField(max_length=50)
    emotion_type = models.CharField(max_length=50, choices=EMOTION_TYPES)
    emotion_class = models.CharField(max_length=20, choices=EMOTION_CLASSES)

    score = models.FloatField()
    ranked = models.JSONField()
    sample_count = models.PositiveIntegerField()

    history_message = models.ForeignKey(
        History,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="emotion_trigger"
    )
    user_feedback_message = models.ForeignKey(
        History,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="emotion_feedback"
    )

    captured_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-captured_at"]
        indexes = [
            models.Index(
                fields=["user", "session"],
                name="emotion_user_session_idx",
            ),
            models.Index(
                fields=["emotion_class"],
                name="emotion_class_idx",
            ),
            models.Index(
                fields=["captured_at"],
                name="emotion_captured_at_idx",
            ),
        ]

    def __str__(self):
        return f"Emotion: {self.emotion_type} ({self.emotion_class}) for user {self.user_id} at {self.captured_at}"


from django.contrib import admin
from .models import Emotion


@admin.register(Emotion)
class EmotionAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "session",
        "emotion_type",
        "emotion_class",
        "score",
        "sample_count",
        "source",
        "captured_at",
        "created_at",
        "history_message",
        "user_feedback_message",
    )

    list_filter = (
        "emotion_type",
        "emotion_class",
        "source",
        "captured_at",
        "created_at",
    )

    search_fields = (
        "user__username",
        "user__email",
        "session__session_key",
        "emotion_type",
        "emotion_class",
    )

    readonly_fields = (
        "created_at",
    )

    ordering = (
        "-captured_at",
    )

    list_per_page = 50