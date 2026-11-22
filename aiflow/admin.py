from django.contrib import admin
from django.utils.html import format_html
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.db.models import Avg, Count, F, FloatField, Max, Min, OuterRef, Q, Subquery, Sum
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Coalesce, ExtractHour, TruncDate, TruncWeek
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django import forms
from datetime import date, datetime, timedelta
from functools import wraps
import json
import logging
from django.contrib.auth.admin import UserAdmin

from aiflow.models import (
    Activity,
    Analysis,
    Answer,
    AppConfigVariable,
    UserDataDefinition,
    DailySummary,
    History,
    Log,
    Question,
    SessionTopic,
    TopicCategory,
    TokenUsage,
    UserActivity,
    UserEntityMemory,
    UserProfile,
    UserSession,
    UserMindState,
    SmartEvent,
    Recommendation,
    KpiResult,
    Game,
    ChatMessage,
    ChatMessageType,
)


def _pretty_json_text(value):
    if value in (None, "", {}, []):
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)
class UserIdMixin:
    def user_id_display(self, obj):
        if hasattr(obj, "user") and obj.user:
            return obj.user_id
        return "-"

    user_id_display.short_description = "User ID"
    user_id_display.admin_order_field = "user_id"

from aiflow.taxonomy import TaxonomyError, get_taxonomy
from aiflow.utils.engagement_cache import bump_kpi_version, kpi_cache_version
from aiflow.utils.time_buckets import (
    HOUR_BUCKETS,
    HOUR_BUCKET_LABELS,
    INACTIVITY_CHOICES,
    WEEKDAY_CHOICES,
    bucket_for_hour,
    hour_filter_q,
    weekday_filter_kwargs,
)

logger = logging.getLogger(__name__)

User = get_user_model()

KPI_DIMENSIONS = (
    "Hemisphere Score",
    "Emotional Rational Score",
    "Mindset Score",
    "Self Awareness",
    "Goals Challenges",
)
DEFAULT_INACTIVITY_THRESHOLD_DAYS = 3
KPI_CACHE_TTL = 600
ENGAGEMENT_PAGE_SIZE = 50

SORTABLE_COLUMNS = {
    "n_sessions",
    "min_duration",
    "avg_duration",
    "max_duration",
    "n_games",
    "avg_game_sec",
    "total_game_sec",
    "last_active",
}
DEFAULT_SORT_FIELD = "last_active"
DEFAULT_SORT_DIR = "desc"

GAME_DURATION_KEY = "duration_sec"


def _inactivity_threshold_days() -> int:
    try:
        row = AppConfigVariable.objects.filter(key="INACTIVITY_THRESHOLD_DAYS").first()
        if row and row.value:
            return max(1, int(row.value))
    except (DatabaseError, ValueError):
        logger.warning("Failed to read INACTIVITY_THRESHOLD_DAYS; using default")
    return DEFAULT_INACTIVITY_THRESHOLD_DAYS


def _require_engagement_access(view_func):
    @wraps(view_func)
    def wrapper(self, request, *args, **kwargs):
        u = request.user
        if not u.is_authenticated:
            raise PermissionDenied
        if not (u.is_superuser or u.has_perm("aiflow.view_user_engagement")):
            raise PermissionDenied
        return view_func(self, request, *args, **kwargs)
    return wrapper


def _format_duration(td):
    if td is None:
        return "—"
    total = int(td.total_seconds())
    if total <= 0:
        return "—"
    return str(total)


def _format_seconds(value):
    if value is None:
        return "—"
    total = int(value)
    if total <= 0:
        return "—"
    return str(total)


def _parse_date(value, fallback):
    if not value:
        return fallback
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return fallback

def _scalar_sub(qs, expr_alias, expr, group_by="user_id"):
    return Subquery(
        qs.values(group_by).annotate(**{expr_alias: expr}).values(expr_alias)[:1]
    )

class UserActivityInline(admin.TabularInline):
    model = UserActivity
    extra = 0  
    fields = ('activity', 'priority', 'active')
    readonly_fields = ('activity', 'priority', 'active')

@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = (
        "user_id_display",
        "timezone",
        "username_display",
        "finished_assessment",
        "user_mind_state",
        "mind_state_badge",
        "short_mind_evidence",
        "primary_trait_focus_complete",
        "llm_trait_focus_complete",
        "conclusion",
        "trait_focus"
    )

    list_filter = (
        "finished_assessment",
        "user_mind_state",
        "llm_trait_focus_complete",
    )

    search_fields = (
        "user__username",
        "user__email",
        "user_mind_evidence",
        "conclusion",
    )

    readonly_fields = (
        "formatted_mind_history",
    )

    fieldsets = (
        (
            "Assessment",
            {
                "fields": (
                    "user",
                    "primary_trait_focus_complete",
                    "finished_assessment",
                    "conclusion",
                )
            },
        ),
        (
            "Mind State Analysis",
            {
                "fields": (
                    "user_mind_state",
                    "user_mind_evidence",
                    "formatted_mind_history",
                )
            },
        ),
        (
            "goals and challenges",
            {
                "fields": (
                    "goal_challenges",
                    "goal_challenges_updated_at",
                )
            },
        ), 
    )

    inlines = [UserActivityInline]

    def user_id_display(self, obj):
        if obj.user:
            return obj.user.id
        return "-"

    user_id_display.short_description = "User ID"
    user_id_display.admin_order_field = "user__id"

    def username_display(self, obj):
        if obj.user:
            return obj.user.username
        return "-"

    username_display.short_description = "Username"
    username_display.admin_order_field = "user__username"

    def short_mind_evidence(self, obj):
        if not obj.user_mind_evidence:
            return "-"
        return obj.user_mind_evidence[:100]

    def formatted_mind_history(self, obj):
        if not obj.user_mind_history:
            return "-"

        last_user_mind_history = obj.user_mind_history[-10:]

        return format_html(
            "<pre style='max-width:900px; white-space:pre-wrap;'>{}</pre>",
            json.dumps(
                last_user_mind_history,
                indent=2,
                ensure_ascii=False
            )
        )

    def mind_state_badge(self, obj):
        colors = {
            UserMindState.PRAGMATIC: "#2563eb",
            UserMindState.EMOTIONAL: "#dc2626",
            UserMindState.NATURAL: "#16a34a",
        }

        state = obj.user_mind_state

        if not state:
            return "-"

        color = colors.get(state, "#6b7280")

        return format_html(
            """
            <span style="
                background:{};
                color:white;
                padding:4px 10px;
                border-radius:12px;
                font-size:12px;
                font-weight:600;
            ">
                {}
            </span>
            """,
            color,
            state.upper()
        )

    short_mind_evidence.short_description = "Mind Evidence"
    formatted_mind_history.short_description = "Mind History"
    mind_state_badge.short_description = "Mind Type"
@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ("question_id","question_text_short", "answers_view", "voice_link")
    search_fields = ("question_text",)
    readonly_fields = ("answers_view", "voice_link")

    def question_text_short(self, obj):
        return obj.question_text[:80] + ("..." if len(obj.question_text) > 80 else "")
    question_text_short.short_description = "Question"

    def answers_view(self, obj):
        html = "<ul style='padding-left:15px;'>"
        for ans in obj.answers:
            html += f"<li>{ans}</li>"
        html += "</ul>"
        return mark_safe(html)
    answers_view.short_description = "Options"

    def voice_link(self, obj):
        if obj.voice:
            return mark_safe("<audio controls src='{}'></audio>".format(obj.voice.url))
        return "-"
    voice_link.short_description = "Voice"

@admin.register(Answer)
class AnswerAdmin(UserIdMixin, admin.ModelAdmin):
    raw_id_fields = ("user", "session")
    list_display = ("short_question", "answer_text", "answer_key", "answer_type", "user_id_display","score", "created_at")
    search_fields = ("answer_text", "question__question_text", "user__username")
    list_select_related = ("question", "user")

    def short_question(self, obj):
        return obj.question.question_text[:50] + ("..." if len(obj.question.question_text) > 50 else "")
    short_question.short_description = "Question"


from django.utils.html import format_html
from django.urls import reverse

@admin.register(Log)
class LogAdmin(admin.ModelAdmin):
    list_display = (
        "session",
        "log_type",
        "name",
        "created_at",
        "view_log",
    )

    search_fields = (
        "session__session_key",
    )

    list_filter = (
        "log_type",
        "created_at",
    )

    readonly_fields = (
        "created_at",
    )

    list_select_related = (
        "session",
        "session__user",
    )

    ordering = ("-created_at",)

    show_full_result_count = False

    def view_log(self, obj):
        url = reverse("admin:log-viewer") + f"?log_id={obj.id}"

        return format_html(
            '<a class="button" style="background:#4f46e5;color:white;padding:5px 10px;border-radius:6px;" href="{}">View</a>',
            url
        )

    view_log.short_description = "Viewer"

    
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "viewer/",
                self.admin_site.admin_view(self.log_view),
                name="log-viewer",
            ),
        ]
        return custom_urls + urls

    def log_view(self, request):

        if not request.user.is_staff:
            return render(request, "admin/403.html", status=403)

        log_id = request.GET.get("log_id")

        log = get_object_or_404(
            Log.objects.select_related("session__user"),
            id=log_id
        )

        return render(request, "admin/log_viewer.html", {
            "log": log,
            "opts": self.model._meta,
            "title": "Log Viewer",
        })
class AnalysisFilterForm(forms.Form):
    start_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
        initial=date.today() - timedelta(days=30)  
    )
    end_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
        initial=date.today() 
    )
# Readable names for the prompt data the token-limit reduction can cut
# (the prompt_data keys in general_agent._build_prompt).
PROMPT_REDUCTION_DATA_LABELS = {
    "other_summaries": "Older session summaries",
    "welcome_history": "Previous welcome messages",
    "previous_session_analysis": "Recurring themes",
    "trait_focus_data": "Trait focus",
    "user_model": "User model",
    "smart_events": "Smart events",
    "current_session_history": "Current session messages",
    "user_kpi": "KPI context",
    "initial_synthesis": "Initial synthesis",
    "smart_event_rules": "Smart event rules",
    "activity_phase": "Activity phase",
    "last_summary": "Last session summary",
    "user_entities": "User entities",
}


def _reduction_label(field):
    return PROMPT_REDUCTION_DATA_LABELS.get(field, field)


# ---------------------------------------------------------------------------
# Session analysis shown on the conversation page: how the session opened,
# what it changed in the user model, and what its prompt lost to the limit.
# ---------------------------------------------------------------------------

OPENING_STRATEGY_LABELS = {
    "continuity": ("Opened with a follow-up", "ok"),
    "context_available": ("Thread kept ready, opened neutrally", "warn"),
    "neutral": ("Neutral opening", "muted"),
}
OPENING_GATE_LABELS = {
    "": "",
    "sensitive": "Sensitive topic",
    "already_followed_up": "Already followed up recently",
    "not_timely": "Not timely now",
    "no_open_question": "Goal or theme with nothing new to ask",
    "below_threshold": "Score below the follow-up threshold",
    "nothing_salient": "Nothing salient to follow up",
}
OPENING_FACTOR_LABELS = (
    ("G", "Goal relevance"),
    ("O", "Open-loop strength"),
    ("S", "Salience"),
    ("C", "Current relevance"),
    ("T", "Timeliness"),
    ("E", "Evidence"),
    ("V", "Validation"),
)
SYNTHESIS_APPLIED_LABELS = (
    ("facts", "Facts"),
    ("observations", "Observations"),
    ("hypotheses", "Hypotheses"),
    ("validations", "Validations"),
    ("rejections", "Rejections"),
    ("goals", "Goals"),
    ("progress", "Progress"),
    ("open_loops", "Open loops"),
    ("closed_loops", "Closed loops"),
)


def _as_list(value):
    return [item for item in value if item not in (None, "", {}, [])] if isinstance(value, list) else []


def _pct(value):
    """0..1 as a 0..100 integer; anything not a number is 0."""
    try:
        return max(0, min(100, round(float(value) * 100)))
    except (TypeError, ValueError):
        return 0


def _short_dt(value):
    return str(value or "")[:16].replace("T", " ")


def _opening_thread(thread):
    if not isinstance(thread, dict):
        return None
    factors = thread.get("factors") if isinstance(thread.get("factors"), dict) else {}
    return {
        "text": thread.get("text") or thread.get("key") or "—",
        "kind": thread.get("kind") or "",
        "source": thread.get("source") or "",
        "item_id": thread.get("item_id"),
        "score": thread.get("score"),
        "score_pct": _pct(thread.get("score")),
        "due_at": _short_dt(thread.get("due_at")),
        "factors": [
            {"code": code, "label": label, "value": factors[code], "pct": _pct(factors[code])}
            for code, label in OPENING_FACTOR_LABELS
            if isinstance(factors.get(code), (int, float))
        ],
    }


def _opening_view(session):
    metadata = session.session_metadata if isinstance(session.session_metadata, dict) else {}
    opening = metadata.get("opening_decision")
    if not isinstance(opening, dict):
        return None
    strategy = opening.get("strategy") or "neutral"
    label, tone = OPENING_STRATEGY_LABELS.get(strategy, (strategy, "muted"))
    gate = opening.get("gate_reason") or ""
    return {
        "strategy": strategy,
        "label": label,
        "tone": tone,
        "gate": OPENING_GATE_LABELS.get(gate, gate),
        "new_user": bool(opening.get("new_user")),
        "decided_at": _short_dt(opening.get("decided_at")),
        "thread": _opening_thread(opening.get("thread")),
        "ranked": [t for t in (_opening_thread(c) for c in _as_list(opening.get("ranked"))) if t],
    }


def _item_names(session, synthesis):
    """item_id → "type · key" for the existing items the synthesis refers to."""
    ids = set()
    for field in ("validations", "rejections", "closed_open_loops"):
        for item in _as_list(synthesis.get(field)):
            if isinstance(item, dict) and str(item.get("item_id", "")).isdigit():
                ids.add(int(item["item_id"]))
    if not ids:
        return {}
    rows = UserData.objects.filter(user_id=session.user_id, pk__in=ids).values_list("pk", "data_type", "key")
    return {pk: f"{data_type} · {key}" for pk, data_type, key in rows}


def _synthesis_view(session):
    synthesis = session.session_synthesis if isinstance(session.session_synthesis, dict) else {}
    if not synthesis:
        return None
    applied = synthesis.get("applied") if isinstance(synthesis.get("applied"), dict) else {}
    names = _item_names(session, synthesis)

    def refs(field, text_key):
        rows = []
        for item in _as_list(synthesis.get(field)):
            if not isinstance(item, dict):
                continue
            item_id = item.get("item_id")
            rows.append({
                "item": names.get(int(item_id)) if str(item_id).isdigit() and int(item_id) in names else f"#{item_id}",
                "text": item.get(text_key) or "",
                "aspect": item.get("aspect") or "",
            })
        return rows

    def dicts(field):
        rows = []
        for item in _as_list(synthesis.get(field)):
            if not isinstance(item, dict):
                continue
            evidence = item.get("evidence")
            if "evidence" in item:
                # A single string would be joined letter by letter.
                item = {**item, "evidence": [evidence] if isinstance(evidence, str) else _as_list(evidence)}
            rows.append(item)
        return rows

    view = {
        "meaningful": bool(synthesis.get("meaningful")),
        "initial_synthesis_offered": bool(synthesis.get("initial_synthesis_offered")),
        "applied": [
            {"label": label, "count": int(applied.get(key) or 0)}
            for key, label in SYNTHESIS_APPLIED_LABELS
        ] if applied else [],
        "applied_failed": "applied" in synthesis and synthesis["applied"] is None,
        "new_facts": dicts("new_facts"),
        "observations": dicts("observations"),
        "hypotheses": [
            {**item, "confidence_pct": _pct(item.get("confidence"))}
            for item in dicts("hypotheses")
        ],
        "goal_changes": [
            {**item, "title": item.get("goal") or item.get("key") or "—"} for item in dicts("goal_changes")
        ],
        "progress": dicts("progress"),
        "open_loops": [
            {**item, "salience_pct": _pct(item.get("salience")),
             "title": item.get("description") or item.get("key") or "—"}
            for item in dicts("open_loops")
        ],
        "closed_open_loops": refs("closed_open_loops", "outcome"),
        "validations": refs("validations", "comment"),
        "rejections": refs("rejections", "comment"),
        "objective_signal_links": [
            (
                f"{link.get('statement') or link.get('key') or '—'}"
                + (f" (measured: {'; '.join(map(str, link.get('signals') or []))})" if link.get("signals") else "")
            ) if isinstance(link, dict) else str(link)
            for link in _as_list(synthesis.get("objective_signal_links"))
        ],
    }
    view["has_items"] = any(view[key] for key in (
        "new_facts", "observations", "hypotheses", "goal_changes", "progress", "open_loops",
        "closed_open_loops", "validations", "rejections", "objective_signal_links",
    ))
    return view


def _reduction_view(session):
    data = session.prompt_reduction if isinstance(session.prompt_reduction, dict) else {}
    if not data.get("reduced"):
        return None
    steps = []
    for build in reversed(_as_list(data.get("builds"))):
        for step in _as_list(build.get("steps")):
            steps.append({
                "built_at": _short_dt(build.get("built_at")),
                "event": build.get("event") or "",
                "mode": build.get("mode") or "",
                "data": _reduction_label(step.get("data")),
                "reason": step.get("reason") or "",
                "tokens_before": step.get("tokens_before"),
                "tokens_after": step.get("tokens_after"),
                "removed_tokens": step.get("removed_tokens"),
                "items": (
                    f"{step['items_before']} → {step['items_after']}" if "items_before" in step else ""
                ),
            })
    return {
        "failed": bool(data.get("failed")),
        "token_limit": data.get("token_limit"),
        "max_initial_tokens": data.get("max_initial_tokens"),
        "max_removed_tokens": data.get("max_removed_tokens"),
        "reduced_builds": data.get("reduced_builds"),
        "last_reduced_at": _short_dt(data.get("last_reduced_at")),
        "removed_data": [_reduction_label(field) for field in _as_list(data.get("removed_data"))],
        "steps": steps,
    }


def session_analysis_context(session):
    """Everything the conversation page's analysis section shows."""
    return {
        "opening": _opening_view(session),
        "synthesis": _synthesis_view(session),
        "reduction": _reduction_view(session),
        "summary": session.session_summary or "",
    }


class PromptReducedFilter(admin.SimpleListFilter):
    title = "prompt trimmed"
    parameter_name = "prompt_trimmed"

    def lookups(self, request, model_admin):
        return (
            ("yes", "Trimmed to fit the token limit"),
            ("failed", "Did not fit even after trimming"),
            ("no", "Not trimmed"),
        )

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(prompt_reduction__reduced=True)
        if self.value() == "failed":
            return queryset.filter(prompt_reduction__failed=True)
        if self.value() == "no":
            return queryset.exclude(prompt_reduction__reduced=True)
        return queryset



# --------------------------------------------------------------------------
# Session connection state (reconnect window, see core/database/sessions.py)
# --------------------------------------------------------------------------

CONNECTION_STATES = {
    # key: (label, colour)
    "connected": ("Connected", "#1e8449"),
    "reconnectable": ("Reconnectable", "#b7950b"),
    "close_out_pending": ("Expired, close-out pending", "#d35400"),
    "expired": ("Expired (closed out)", "#7f8c8d"),
    "closed": ("Closed", "#7f8c8d"),
    "finished": ("Ended (END SESSION)", "#2e86c1"),
    "archive": ("Archived", "#7f8c8d"),
}


def _reconnect_info(session):
    metadata = session.session_metadata if isinstance(session.session_metadata, dict) else {}
    return metadata.get("reconnect") or {}


def session_connection_state(session, now=None):
    now = now or timezone.now()
    if session.status == "active":
        return "connected"
    if session.status == "finished":
        return "finished"
    if session.status == "archive":
        return "archive"
    info = _reconnect_info(session)
    if not info.get("suspended_at"):
        return "closed"
    if info.get("closed_out_at"):
        return "expired"
    if session.expired_at and session.expired_at > now:
        return "reconnectable"
    return "close_out_pending"


def _reconnectable_q(now):
    return Q(status="disactive", session_metadata__has_key="reconnect") & ~Q(
        session_metadata__reconnect__has_key="closed_out_at"
    )


class ConnectionStateFilter(admin.SimpleListFilter):
    title = "connection state"
    parameter_name = "connection_state"

    def lookups(self, request, model_admin):
        return tuple((key, label) for key, (label, _) in CONNECTION_STATES.items())

    def queryset(self, request, queryset):
        value = self.value()
        now = timezone.now()
        open_suspended = _reconnectable_q(now)
        if value == "connected":
            return queryset.filter(status="active")
        if value == "finished":
            return queryset.filter(status="finished")
        if value == "archive":
            return queryset.filter(status="archive")
        if value == "reconnectable":
            return queryset.filter(open_suspended, expired_at__gt=now)
        if value == "close_out_pending":
            return queryset.filter(open_suspended).filter(Q(expired_at__lte=now) | Q(expired_at__isnull=True))
        if value == "expired":
            return queryset.filter(status="disactive", session_metadata__reconnect__has_key="closed_out_at")
        if value == "closed":
            return queryset.filter(status="disactive").exclude(session_metadata__has_key="reconnect")
        return queryset


@admin.register(UserSession)
class UserSessionAdmin(UserIdMixin, admin.ModelAdmin):
    list_display = (
        "session_key",
        "user_id_display",
        "connection_state",
        "status",
        "duration",
        "real_duration",
        "last_interaction",
        "is_ready_for_analysis",
        "idle_session",
        "prompt_trimmed",
        "created_at",
        "disactivate_at",
        "expired_at",
        "view_static_link",
        "view_history_link",
    )
    list_filter = (ConnectionStateFilter, PromptReducedFilter)
    show_full_result_count = False
    readonly_fields = (
        "created_at", "connection_details", "session_metadata",
        "prompt_reduction_report", "prompt_reduction",
    )
    search_fields = ("user__username", "user__id", "session_key")

    change_list_template = "admin/usersession_changelist.html"

    @admin.display(description="Connection")
    def connection_state(self, obj):
        now = timezone.now()
        state = session_connection_state(obj, now)
        label, colour = CONNECTION_STATES[state]
        extra = ""
        if state == "reconnectable":
            minutes = max(0, int((obj.expired_at - now).total_seconds() // 60))
            extra = f" · {minutes} min left"
        resumes = int(_reconnect_info(obj).get("resumes") or 0)
        if resumes:
            extra += f" · resumed {resumes}×"
        return format_html(
            '<span style="color:{};font-weight:600">● {}</span><span style="color:#666">{}</span>',
            colour, label, extra,
        )

    @admin.display(description="Connection / reconnect")
    def connection_details(self, obj):
        now = timezone.now()
        state = session_connection_state(obj, now)
        label, colour = CONNECTION_STATES[state]
        info = _reconnect_info(obj)

        def when(value):
            if not value:
                return "—"
            text = value.isoformat() if hasattr(value, "isoformat") else str(value)
            return text[:19].replace("T", " ")

        if state == "reconnectable":
            seconds = int((obj.expired_at - now).total_seconds())
            window = f"open, {seconds // 60} min {seconds % 60} s left (until {when(obj.expired_at)})"
        elif state == "connected":
            window = "a client is connected now"
        elif state == "close_out_pending":
            window = f"passed at {when(obj.expired_at)}; summary and analyses not run yet"
        elif state == "expired":
            window = "closed: no reconnect possible"
        elif state == "finished":
            window = "ended with END SESSION: no reconnect"
        else:
            window = "closed before the reconnect window existed, or marked idle"

        rows = [
            ("State", format_html('<span style="color:{};font-weight:600">● {}</span>', colour, label)),
            ("Reconnect window", window),
            ("Last disconnect", when(info.get("suspended_at") or obj.disactivate_at)),
            ("Reconnects", int(info.get("resumes") or 0)),
            ("Last reconnect", when(info.get("last_resumed_at"))),
            ("Closed out (summary + analyses)", when(info.get("closed_out_at"))),
        ]
        body = "".join(
            str(format_html("<tr><th style='text-align:left;padding-right:16px'>{}</th><td>{}</td></tr>", k, v))
            for k, v in rows
        )
        return mark_safe(f"<table>{body}</table>")

    @admin.display(description="Prompt trimmed")
    def prompt_trimmed(self, obj):
        data = obj.prompt_reduction if isinstance(obj.prompt_reduction, dict) else {}
        if not data.get("reduced"):
            return "—"
        color = "#c0392b" if data.get("failed") else "#d35400"
        return format_html(
            '<span style="color:{};font-weight:600" title="{}">✂ −{} tokens</span>',
            color,
            ", ".join(_reduction_label(field) for field in data.get("removed_data") or []),
            f"{int(data.get('max_removed_tokens') or 0):,}",
        )

    @admin.display(description="Prompt trimming")
    def prompt_reduction_report(self, obj):
        data = obj.prompt_reduction if isinstance(obj.prompt_reduction, dict) else {}
        if not data.get("reduced"):
            return "Not trimmed: the prompt fit the token limit."

        summary = format_html(
            "<p><b>Status:</b> {} &nbsp; <b>Token limit:</b> {} &nbsp; "
            "<b>Largest prompt:</b> {} tokens &nbsp; <b>Most removed:</b> {} tokens &nbsp; "
            "<b>Trimmed builds:</b> {} &nbsp; <b>Last trimmed:</b> {}</p>"
            "<p><b>Data types cut:</b> {}</p>",
            "Did not fit even after trimming" if data.get("failed") else "Trimmed to fit",
            f"{int(data.get('token_limit') or 0):,}",
            f"{int(data.get('max_initial_tokens') or 0):,}",
            f"{int(data.get('max_removed_tokens') or 0):,}",
            data.get("reduced_builds") or 0,
            data.get("last_reduced_at") or "—",
            ", ".join(_reduction_label(field) for field in data.get("removed_data") or []) or "—",
        )

        rows = []
        for build in reversed(data.get("builds") or []):
            for step in build.get("steps") or []:
                items = (
                    f"{step['items_before']} → {step['items_after']}"
                    if "items_before" in step else ""
                )
                rows.append(format_html(
                    "<tr><td>{}</td><td>{} / {}</td><td>{}</td><td>{}</td>"
                    "<td>{} → {}</td><td>{}</td></tr>",
                    build.get("built_at", "")[:19].replace("T", " "),
                    build.get("event") or "—",
                    build.get("mode") or "—",
                    _reduction_label(step.get("data")),
                    step.get("reason") or "",
                    f"{int(step.get('tokens_before') or 0):,}",
                    f"{int(step.get('tokens_after') or 0):,}",
                    f"−{int(step.get('removed_tokens') or 0):,}" + (f" ({items} items)" if items else ""),
                ))
        table = format_html(
            '<table style="margin-top:8px"><thead><tr><th>Built at</th><th>Event / mode</th>'
            "<th>Data</th><th>Step</th><th>Tokens</th><th>Removed</th></tr></thead><tbody>{}</tbody></table>",
            mark_safe("".join(rows)),
        )
        return format_html("{}{}", summary, table)

    def view_history_link(self, obj):
        url = reverse("admin:view_session_history", args=[obj.id])
        return mark_safe(f"<a href='{url}'>View History</a>")

    def view_static_link(self, obj):
        url = reverse("admin:view_session_static", args=[obj.id])
        return mark_safe(f"<a href='{url}'>View Static</a>")

    view_history_link.short_description = "History"
    view_static_link.short_description = "Static"

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "session/<int:session_id>/history/",
                self.admin_site.admin_view(self.session_history_view),
                name="view_session_history",
            ),
            path(
                "session/<int:session_id>/static/",
                self.admin_site.admin_view(self.session_static_view),
                name="view_session_static",
            ),
            path(
                "analysis/",
                self.admin_site.admin_view(self.session_analysis_view),
                name="view_session_analysis",
            ),
            path(
                "engagement/",
                self.admin_site.admin_view(self.engagement_view),
                name="view_user_engagement",
            ),
        ]
        return custom_urls + urls

    def session_history_view(self, request, session_id):
        session = get_object_or_404(UserSession, id=session_id)

        history = History.objects.filter(session=session).order_by("created_at")
        logs_tool = Log.objects.filter(session=session, log_type="Tool").order_by("-created_at")
        logs_error = Log.objects.filter(session=session, log_type__in=["Realtime", "Chat"]).order_by("-created_at")

        # Sessions saved since ChatMessage existed get the step-by-step
        # timeline; older ones keep the per-turn table below.
        messages = list(
            ChatMessage.objects.filter(session=session)
            .select_related("history", "history__guardrail")
        )
        for message in messages:
            message.input_pretty = _pretty_json_text(message.tool_input)
            message.output_pretty = _pretty_json_text(message.tool_output)
            message.details_pretty = _pretty_json_text(message.metadata.get("details"))
        message_counts = {
            value: sum(1 for m in messages if m.message_type == value)
            for value in ChatMessageType.values
        }

        gettoknowyou_history = history.filter(is_gettoknowyou=True)

        gettoknowyou_start = gettoknowyou_history.filter(
            start_gettoknowyou=True
        ).order_by("created_at").first()

        gettoknowyou_finish = gettoknowyou_history.filter(
            finish_gettoknowyou=True
        ).order_by("created_at").last()

        gettoknowyou_duration = None

        if gettoknowyou_start and gettoknowyou_finish:
            gettoknowyou_duration = (
                gettoknowyou_finish.created_at -
                gettoknowyou_start.created_at
            )

        gettoknowyou_stats = {
            "total": gettoknowyou_history.count(),
            "starts": gettoknowyou_history.filter(
                start_gettoknowyou=True
            ).count(),
            "finishes": gettoknowyou_history.filter(
                finish_gettoknowyou=True
            ).count(),
            "start_at": gettoknowyou_start.created_at if gettoknowyou_start else None,
            "finish_at": gettoknowyou_finish.created_at if gettoknowyou_finish else None,
            "duration": gettoknowyou_duration,
            "completed": bool(gettoknowyou_finish),
        }

        context = dict(
            self.admin_site.each_context(request),
            session=session,
            history=history,
            logs_tool=logs_tool,
            logs_error=logs_error,
            gettoknowyou_history=gettoknowyou_history,
            gettoknowyou_stats=gettoknowyou_stats,
            messages_timeline=messages,
            message_counts=message_counts,
            analysis=session_analysis_context(session),
        )

        return render(request, "admin/session_history.html", context)
    def session_static_view(self, request, session_id):
        session = get_object_or_404(UserSession, id=session_id)
        context = dict(
            self.admin_site.each_context(request),
            session=session,
        )
        return render(request, "admin/session_static.html", context)

    def session_analysis_view(self, request):
        form = AnalysisFilterForm(request.GET or None)

        sessions = UserSession.objects.all()

        if form.is_valid():
            start_date = form.cleaned_data.get('start_date')
            end_date = form.cleaned_data.get('end_date')

            if start_date:
                sessions = sessions.filter(created_at__date__gte=start_date)
            if end_date:
                sessions = sessions.filter(created_at__date__lte=end_date)

        stats = sessions.aggregate(
            total_users=Count('user', distinct=True),
            total_sessions=Count('id'),
            total_duration=Sum('duration'),
            ready_sessions=Count('id', filter=Q(is_ready_for_analysis=True)),
            analyzed_sessions=Count('id', filter=Q(is_analyses=True)),
            real_duration=Sum('real_duration'),
            total_tokens=Sum('tolal_tokens_count'),
            input_tokens=Sum('tolal_tokens_input'),
            output_tokens=Sum('tolal_tokens_output'),
            total_audio_length=Sum('total_user_audio_length'),
        )

        # Guardrail exits (scenarios G and H): turns where a guardrail was applied.
        guardrail_turns = History.objects.filter(session__in=sessions, is_harmful=True)
        stats.update(guardrail_turns.aggregate(
            guardrail_turns=Count('id'),
            guardrail_sessions=Count('session', distinct=True),
        ))
        stats["guardrail_by_action"] = list(
            guardrail_turns.values("guardrail__action")
            .annotate(n=Count("id"))
            .order_by("-n")
        )

        context = dict(
            self.admin_site.each_context(request),
            stats=stats,
            form=form,
        )
        return render(request, "admin/session_analysis.html", context)

    @_require_engagement_access
    def engagement_view(self, request):
        today = timezone.localdate()
        start = _parse_date(request.GET.get("start"), today - timedelta(days=30))
        end = _parse_date(request.GET.get("end"), today)
        if start > end:
            start, end = end, start

        weekday_raw = request.GET.get("weekday", "")
        hour_bucket = request.GET.get("hour_bucket", "")
        inactive_filter = request.GET.get("inactive", "")
        topic_filter = request.GET.get("topic", "")
        sort_raw = request.GET.get("sort", "")
        user_id_raw = request.GET.get("user", "")

        sort_field, sort_dir = DEFAULT_SORT_FIELD, DEFAULT_SORT_DIR
        sort_is_default = True
        if sort_raw:
            candidate = sort_raw.lstrip("-")
            if candidate in SORTABLE_COLUMNS:
                sort_field = candidate
                sort_dir = "desc" if sort_raw.startswith("-") else "asc"
                sort_is_default = False

        try:
            selected_user_id = int(user_id_raw) if user_id_raw else None
        except ValueError:
            selected_user_id = None

        threshold_days = _inactivity_threshold_days()
        inactivity_cutoff = timezone.now() - timedelta(days=threshold_days)

        session_base_filter = Q(created_at__date__gte=start, created_at__date__lte=end)
        if weekday_raw != "":
            try:
                session_base_filter &= Q(**weekday_filter_kwargs(int(weekday_raw)))
            except (ValueError, KeyError):
                pass
        if hour_bucket in HOUR_BUCKET_LABELS:
            session_base_filter &= hour_filter_q(hour_bucket)

        sessions_for_user = UserSession.objects.filter(
            session_base_filter, user=OuterRef("pk")
        )
        sessions_all_for_user = UserSession.objects.filter(user=OuterRef("pk"))
        topic_history_for_user = History.objects.filter(
            user=OuterRef("pk"),
            created_at__date__gte=start,
            created_at__date__lte=end,
        )
        games_for_user = Log.objects.filter(
            name="submit_game",
            session__user=OuterRef("pk"),
            created_at__date__gte=start,
            created_at__date__lte=end,
        )
        game_dsec = Cast(KeyTextTransform(GAME_DURATION_KEY, "value"), FloatField())

        users_qs = User.objects.annotate(
            user_id=F("id"),
            n_sessions=Coalesce(
                _scalar_sub(sessions_for_user, "c", Count("id")), 0
            ),
            min_duration=_scalar_sub(sessions_for_user, "v", Min("real_duration")),
            avg_duration=_scalar_sub(sessions_for_user, "v", Avg("real_duration")),
            max_duration=_scalar_sub(sessions_for_user, "v", Max("real_duration")),
            last_active=_scalar_sub(sessions_for_user, "v", Max("created_at")),
            last_active_ever=_scalar_sub(
                sessions_all_for_user, "v", Max("created_at")
            ),
            n_games=Coalesce(
                _scalar_sub(games_for_user, "c", Count("id"), group_by="session__user"), 0
            ),
            total_game_sec=_scalar_sub(
                games_for_user, "v", Sum(game_dsec), group_by="session__user"
            ),
            avg_game_sec=_scalar_sub(
                games_for_user, "v", Avg(game_dsec), group_by="session__user"
            ),
            n_topic_professional=Coalesce(
                _scalar_sub(
                    topic_history_for_user.filter(topic_category=TopicCategory.PROFESSIONAL),
                    "c", Count("id"),
                ), 0
            ),
            n_topic_personal=Coalesce(
                _scalar_sub(
                    topic_history_for_user.filter(topic_category=TopicCategory.PERSONAL),
                    "c", Count("id"),
                ), 0
            ),
            n_topic_abstract=Coalesce(
                _scalar_sub(
                    topic_history_for_user.filter(topic_category=TopicCategory.ABSTRACT),
                    "c", Count("id"),
                ), 0
            ),
            n_topic_miscellaneous=Coalesce(
                _scalar_sub(
                    topic_history_for_user.filter(topic_category=TopicCategory.MISCELLANEOUS),
                    "c", Count("id"),
                ), 0
            ),
            # Catch-all: legacy 'private'/'other' and untagged turns.
            n_topic_other=Coalesce(
                _scalar_sub(
                    topic_history_for_user.filter(
                        Q(topic_category=TopicCategory.OTHER)
                        | Q(topic_category=TopicCategory.PRIVATE)
                        | Q(topic_category__isnull=True)
                    ),
                    "c", Count("id"),
                ), 0
            ),
        )

        topic_filter_columns = {
            TopicCategory.PROFESSIONAL.value: "n_topic_professional",
            TopicCategory.PERSONAL.value: "n_topic_personal",
            TopicCategory.ABSTRACT.value: "n_topic_abstract",
            TopicCategory.MISCELLANEOUS.value: "n_topic_miscellaneous",
            # Legacy values fold into the catch-all 'other' bucket.
            TopicCategory.PRIVATE.value: "n_topic_other",
            TopicCategory.OTHER.value: "n_topic_other",
        }
        if topic_filter in topic_filter_columns:
            column = topic_filter_columns[topic_filter]
            users_qs = users_qs.filter(**{f"{column}__gt": 0})

        if selected_user_id:
            users_qs = users_qs.filter(pk=selected_user_id)
        else:
            if inactive_filter == "never":
                users_qs = users_qs.filter(last_active_ever__isnull=True)
            elif inactive_filter == "inactive":
                users_qs = users_qs.filter(last_active_ever__lt=inactivity_cutoff)
            elif inactive_filter == "active":
                users_qs = users_qs.filter(last_active_ever__gte=inactivity_cutoff)

        order_expr = F(sort_field)
        order_expr = order_expr.desc(nulls_last=True) if sort_dir == "desc" else order_expr.asc(nulls_last=True)
        users_qs = users_qs.order_by(order_expr, "pk")

        users_qs = users_qs[:ENGAGEMENT_PAGE_SIZE]

        now = timezone.now()
        rows = []
        for u in users_qs:
            last = u.last_active
            last_ever = u.last_active_ever
            inactive_days = None
            inactive_badge = "never"
            if last_ever is not None:
                inactive_days = (now - last_ever).days
                inactive_badge = "inactive" if inactive_days > threshold_days else "active"
            rows.append({
                "user": u.user_id,
                "n_sessions": u.n_sessions,
                "min_duration": _format_duration(u.min_duration),
                "avg_duration": _format_duration(u.avg_duration),
                "max_duration": _format_duration(u.max_duration),
                "n_games": u.n_games,
                "avg_game_duration": _format_seconds(u.avg_game_sec),
                "total_game_duration": _format_seconds(u.total_game_sec),
                "n_topic_professional": u.n_topic_professional,
                "n_topic_personal": u.n_topic_personal,
                "n_topic_abstract": u.n_topic_abstract,
                "n_topic_miscellaneous": u.n_topic_miscellaneous,
                "n_topic_other": u.n_topic_other,
                "last_active": last,
                "inactive_days": inactive_days,
                "inactive_badge": inactive_badge,
            })

        sessions_for_hour_qs = UserSession.objects.filter(session_base_filter)
        if selected_user_id:
            sessions_for_hour_qs = sessions_for_hour_qs.filter(user_id=selected_user_id)
        hour_rows = (
            sessions_for_hour_qs.annotate(h=ExtractHour("created_at"))
            .values("h")
            .annotate(n=Count("id"))
            .order_by("h")
        )
        totals = {label: 0 for label in HOUR_BUCKET_LABELS}
        for r in hour_rows:
            h = r["h"]
            if h is None:
                continue
            totals[bucket_for_hour(int(h))] += r["n"]
        grand = sum(totals.values()) or 1
        hour_hist = [
            {
                "label": label,
                "count": totals[label],
                "pct": round(totals[label] * 100 / grand, 1),
            }
            for label in HOUR_BUCKET_LABELS
        ]

        kpi_cache_key = (
            f"admin_kpi:v{kpi_cache_version()}:"
            f"{selected_user_id or 'all'}:{start.isoformat()}:{end.isoformat()}"
        )
        kpi_rows = cache.get(kpi_cache_key)
        if kpi_rows is None:
            kpi_qs = Analysis.objects.filter(
                created_at__date__gte=start,
                created_at__date__lte=end,
                numeric_score__isnull=False,
            )
            if selected_user_id:
                kpi_qs = kpi_qs.filter(user_id=selected_user_id)

            daily_qs = (
                kpi_qs.annotate(d=TruncDate("created_at"))
                .values("name", "d")
                .annotate(avg=Avg("numeric_score"))
                .order_by("name", "d")
            )
            weekly_qs = (
                kpi_qs.annotate(w=TruncWeek("created_at"))
                .values("name", "w")
                .annotate(avg=Avg("numeric_score"))
                .order_by("name", "w")
            )
            daily_by_name = {name: [] for name in KPI_DIMENSIONS}
            weekly_by_name = {name: [] for name in KPI_DIMENSIONS}
            for r in daily_qs:
                bucket = daily_by_name.setdefault(r["name"], [])
                bucket.append({"date": r["d"], "avg": round(r["avg"], 2) if r["avg"] is not None else None})
            for r in weekly_qs:
                bucket = weekly_by_name.setdefault(r["name"], [])
                bucket.append({"date": r["w"], "avg": round(r["avg"], 2) if r["avg"] is not None else None})

            kpi_rows = []
            for name in KPI_DIMENSIONS:
                daily_points = daily_by_name.get(name, [])
                weekly_points = weekly_by_name.get(name, [])
                kpi_rows.append({
                    "name": name,
                    "daily": daily_points,
                    "weekly": weekly_points,
                    "spark_daily": _sparkline_svg([p["avg"] for p in daily_points]),
                    "spark_weekly": _sparkline_svg([p["avg"] for p in weekly_points]),
                    "today_avg": daily_points[-1]["avg"] if daily_points else None,
                    "week_avg": weekly_points[-1]["avg"] if weekly_points else None,
                })
            cache.set(kpi_cache_key, kpi_rows, KPI_CACHE_TTL)

        selected_user = None
        detail = None
        if selected_user_id:
            try:
                selected_user = User.objects.get(pk=selected_user_id)
            except User.DoesNotExist:
                selected_user = None
            try:
                Log.objects.create(
                    log_type="admin_access",
                    name="engagement_detail",
                    value={
                        "viewer_id": request.user.id,
                        "viewer": request.user.get_username(),
                        "target_user_id": selected_user_id,
                        "target": selected_user.get_username() if selected_user else None,
                        "found": bool(selected_user),
                    },
                )
            except (DatabaseError, ValueError):
                logger.warning("Failed to write admin_access audit log")
            if selected_user:
                detail = self._build_engagement_detail(
                    selected_user, start, end, session_base_filter
                )

        sortable_columns = _build_sortable_columns(sort_field, sort_dir)
        context = dict(
            self.admin_site.each_context(request),
            title="User Engagement Dashboard",
            rows=rows,
            sortable_columns=sortable_columns,
            hour_hist=hour_hist,
            hour_buckets=HOUR_BUCKET_LABELS,
            kpi_rows=kpi_rows,
            start=start,
            end=end,
            weekday_choices=WEEKDAY_CHOICES,
            inactivity_choices=INACTIVITY_CHOICES,
            topic_choices=TopicCategory.choices,
            filters={
                "start": start.isoformat(),
                "end": end.isoformat(),
                "weekday": weekday_raw,
                "hour_bucket": hour_bucket,
                "inactive": inactive_filter,
                "topic": topic_filter,
                "sort": sort_raw,
            },
            sort_field=sort_field,
            sort_dir=sort_dir,
            sort_is_default=sort_is_default,
            selected_user=selected_user,
            detail=detail,
            threshold_days=threshold_days,
        )
        return render(request, "admin/engagement.html", context)

    def _build_engagement_detail(self, user, start, end, session_base_filter):
        sessions = (
            UserSession.objects.filter(session_base_filter, user=user)
            .order_by("-created_at")[:20]
        )
        games_qs = (
            Log.objects.filter(
                name="submit_game",
                session__user=user,
                created_at__date__gte=start,
                created_at__date__lte=end,
            )
            .select_related("session")
            .annotate(dsec=Cast(KeyTextTransform(GAME_DURATION_KEY, "value"), FloatField()))
            .order_by("-created_at")[:50]
        )
        games = []
        total_game_seconds = 0.0
        for g in games_qs:
            secs = g.dsec
            if secs:
                total_game_seconds += float(secs)
            games.append({
                "created_at": g.created_at,
                "session": g.session,
                "value": g.value,
                "duration": _format_seconds(secs),
            })
        topic_counts = {c.value: 0 for c in TopicCategory}
        topic_counts["null"] = 0
        topic_rows = (
            History.objects.filter(
                user=user, created_at__date__gte=start, created_at__date__lte=end
            )
            .values("topic_category")
            .annotate(n=Count("id"))
        )
        for r in topic_rows:
            key = r["topic_category"] or "null"
            topic_counts[key] = topic_counts.get(key, 0) + r["n"]

        # Catch-all shown in the panel: legacy 'private'/'other' and untagged.
        topic_counts["other_total"] = (
            topic_counts.get(TopicCategory.OTHER.value, 0)
            + topic_counts.get(TopicCategory.PRIVATE.value, 0)
            + topic_counts.get("null", 0)
        )

        return {
            "sessions": sessions,
            "games": games,
            "total_game_duration": _format_seconds(total_game_seconds),
            "topic_counts": topic_counts,
            "category_rows": _category_rows(user, start, end),
        }


def _category_rows(user, start, end):
    """Per-category session counts from the taxonomy classification."""
    rows = (
        SessionTopic.objects.filter(
            session__user=user,
            session__created_at__date__gte=start,
            session__created_at__date__lte=end,
        )
        .values("topic_id", "subtopic_id", "grouping")
        .annotate(n=Count("session", distinct=True))
        .order_by("-n", "topic_id")
    )
    try:
        taxonomy = get_taxonomy()
    except TaxonomyError:
        logger.warning("Taxonomy unavailable; showing raw category ids")
        taxonomy = None

    return [
        {
            "label": _category_label(taxonomy, r["topic_id"], r["subtopic_id"]),
            "grouping": r["grouping"],
            "count": r["n"],
        }
        for r in rows
    ]


def _category_label(taxonomy, topic_id, subtopic_id):
    if taxonomy is None:
        return f"{topic_id} / {subtopic_id}" if subtopic_id else topic_id
    topic = taxonomy.topic(topic_id)
    topic_label = topic.label if topic else topic_id
    if not subtopic_id:
        return topic_label
    subtopic = taxonomy.subtopic(subtopic_id)
    return f"{topic_label} / {subtopic.label if subtopic else subtopic_id}"


SORTABLE_COLUMN_LAYOUT = (
    ("n_sessions", "Sessions", True),
    ("min_duration", "Min (s)", True),
    ("avg_duration", "Avg (s)", True),
    ("max_duration", "Max (s)", True),
    ("n_games", "Games", True),
    ("avg_game_sec", "Avg game (s)", True),
    ("total_game_sec", "Play time (s)", True),
)


def _build_sortable_columns(sort_field, sort_dir):
    columns = []
    for field, label, numeric in SORTABLE_COLUMN_LAYOUT:
        active = sort_field == field
        if active and sort_dir == "desc":
            next_sort = field
        else:
            next_sort = f"-{field}"
        columns.append({
            "field": field,
            "label": label,
            "numeric": numeric,
            "active": active,
            "next_sort": next_sort,
        })
    return columns


def _sparkline_svg(values, width=120, height=28, stroke="#417690"):
    points = [v for v in values if v is not None]
    if len(points) < 2:
        return mark_safe(
            f"<svg width='{width}' height='{height}'>"
            f"<text x='4' y='{height - 8}' font-size='10' fill='#999'>—</text></svg>"
        )
    lo = min(points)
    hi = max(points)
    span = (hi - lo) or 1
    n = len(points)
    coords = []
    for i, v in enumerate(points):
        x = round(i * (width - 2) / (n - 1) + 1, 2)
        y = round(height - 2 - ((v - lo) / span) * (height - 4), 2)
        coords.append(f"{x},{y}")
    pts = " ".join(coords)
    return mark_safe(
        f"<svg width='{width}' height='{height}' viewBox='0 0 {width} {height}'>"
        f"<polyline fill='none' stroke='{stroke}' stroke-width='1.5' points='{pts}' />"
        f"</svg>"
    )


import json
import re

from django.contrib import admin
from django.utils.html import escape
from django.utils.safestring import mark_safe


def extract_json(text):
    if not text:
        return None

    try:
        return json.loads(text)
    except Exception:
        pass

    match = re.search(r'\{.*\}', text, re.DOTALL)
    if not match:
        return None

    try:
        return json.loads(match.group())
    except Exception:
        return None


# -----------------------------
# JSON Tree Renderer
# -----------------------------
def render_json_tree(data):
    if isinstance(data, dict):
        items = []
        for key, value in data.items():
            items.append(f"""
                <li>
                    <details>
                        <summary><b>{escape(str(key))}</b></summary>
                        {render_json_tree(value)}
                    </details>
                </li>
            """)
        return f"<ul style='padding-left:15px;'>{''.join(items)}</ul>"

    elif isinstance(data, list):
        items = []
        for i, value in enumerate(data):
            items.append(f"""
                <li>
                    <details>
                        <summary>[{i}]</summary>
                        {render_json_tree(value)}
                    </details>
                </li>
            """)
        return f"<ul style='padding-left:15px;'>{''.join(items)}</ul>"

    elif isinstance(data, (int, float)):
        return f"<span style='color:#0a7'>{data}</span>"

    elif isinstance(data, bool):
        return f"<span style='color:#06c'>{str(data).lower()}</span>"

    elif data is None:
        return "<span style='color:#888'>null</span>"

    return f"<span style='color:#c66'>\"{escape(str(data))}\"</span>"

@admin.register(Analysis)
class AnalysisAdmin(UserIdMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "source",
        "user_id_display",
        "response2_tree",
        "created_at",
        "linked_sessions",
    )
    list_filter = ("source",)
    search_fields = (
        "sessions__session_key",
    )

    readonly_fields = ("response2_tree",)
    
    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("sessions__user")

    
    @admin.display(description="Response (JSON)")
    def response2_tree(self, obj):
        if not obj.response2:
            return "-"

        data = extract_json(obj.response2)

        if not data:
            return obj.response2

        html = render_json_tree(data)

        return mark_safe(f"""
        <div style="
            background:#ffffff;
            color:#222;
            padding:12px;
            border-radius:6px;
            max-height:600px;
            overflow:auto;
            font-family:monospace;
            font-size:13px;
            border:1px solid #ddd;
        ">
            {html}
        </div>
        """)

    @admin.display(description="Sessions")
    def linked_sessions(self, obj):
        sessions = obj.sessions.all()

        if not sessions:
            return "-"

        items = "".join(
            f"""
            <li>
                {escape(session.session_key)}
                <small>({escape(session.user.username)})</small>
            </li>
            """
            for session in sessions
        )

        return mark_safe(f"""
        <ul style="margin:0;padding-left:15px;">
            {items}
        </ul>
        """)
@admin.register(Activity)
class ActivityAdmin(admin.ModelAdmin):
    list_display = ("name","description","priority", "created_at")
    list_editable = ("priority", "description")
    ordering = ("priority", "created_at")

@admin.register(UserEntityMemory)
class UserEntityMemoryAdmin(UserIdMixin, admin.ModelAdmin):
    list_display = ("user_id_display", "entities_formatted", "updated_at")

    @admin.display(description="Entities")
    def entities_formatted(self, obj):
        if not obj.entities:
            return "-"

        html = render_json_tree(obj.entities)

        return mark_safe(f"""
        <div style="
            background:#fff;
            border:1px solid #ddd;
            padding:10px;
            border-radius:6px;
            max-height:500px;
            overflow:auto;
            font-family:monospace;
            font-size:13px;
        ">
            {html}
        </div>
        """)

@admin.register(AppConfigVariable)
class AppConfigVariableAdmin(admin.ModelAdmin):
    list_display = ("key", "value", "description", "updated_at")
    search_fields = ("key", "value")
    list_editable = ("value", "description")

@admin.register(DailySummary)
class DailySummaryAdmin(UserIdMixin, admin.ModelAdmin):
    list_display = ("user_id_display", "date", "short_summary")
    search_fields = ("user__username", "summary_text")
    readonly_fields = ("summary_text",)  

    ordering = ("-date", "user")

    def short_summary(self, obj):
        if obj.summary_text:
            return obj.summary_text[:100] + ("..." if len(obj.summary_text) > 100 else "")
        return "-"
    short_summary.short_description = "Summary"

    def summary_pretty(self, obj):
        safe_text = obj.summary_text.replace("<", "&lt;").replace(">", "&gt;")
        return mark_safe(f"<pre>{safe_text}</pre>")

    def get_readonly_fields(self, request, obj=None):
        if obj:  
            return ("summary_pretty", "summary_text")
        return ("summary_text",) 

@admin.register(KpiResult)
class KpiResultAdmin(UserIdMixin, admin.ModelAdmin):
    list_display = ("user_id_display", "calculation_date", "updated_at")
    search_fields = ("user__username", "user__email")
    list_filter = ("calculation_date",)
    ordering = ("-calculation_date", "user")

User = get_user_model()

admin.site.unregister(User)


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = (
        "id",
        "username",
    )

@admin.register(SmartEvent)
class SmartEventAdmin(admin.ModelAdmin):
    raw_id_fields = ("user", "session", "parent_event")
    list_display = (
        "event_type",
        "user",
        "status",
        "execute_at",
        "recurrence_key",
        "priority",
        "created_at",
    )

    list_filter = (
        "event_type",
        "status",
        "priority",
        "created_at",
    )

    search_fields = (
        "user__username",
        "user__email",
        "event_type",
        "recurrence_key",
        "outcome",
    )

    ordering = ("-created_at",)

    list_per_page = 25

def pretty_json(data):
    return format_html(
        "<pre style='background:#1e1e1e;color:#00ff88;padding:10px;border-radius:6px;overflow:auto'>{}</pre>",
        json.dumps(data or {}, indent=2, ensure_ascii=False)
    )

@admin.register(TokenUsage)
class TokenUsageAdmin(admin.ModelAdmin):

    change_list_template = (
        "admin/token_usage_change_list.html"
    )
    list_display = (
        "stage",
        "model_name",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "created_at",
    )

    list_filter = (
        "stage",
        "model_name",
        "created_at",
    )

    search_fields = (
        "stage",
        "model_name",
    )

    readonly_fields = (
        "created_at",
        "total_tokens",
    )

    ordering = ("-created_at",)
    list_per_page = 50

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(
            request,
            extra_context=extra_context
        )

        try:
            queryset = response.context_data["cl"].queryset

            totals = queryset.aggregate(
                total_input=Sum("input_tokens"),
                total_output=Sum("output_tokens"),
                total_tokens=Sum("total_tokens"),
            )

            response.context_data["token_totals"] = totals

        except Exception:
            pass

        return response


@admin.register(Recommendation)
class RecommendationAdmin(admin.ModelAdmin):
    
    raw_id_fields = ("user", "session")
    list_display = (
        "id",
        "user",
        "type",
        "applied",
        "created_at",
    )

    list_filter = (
        "type",
        "applied",
        "created_at",
    )

    search_fields = (
        "user__username",
        "user__email",
        "type",
    )

    ordering = ("-created_at",)

    list_per_page = 25

from aiflow.models import Guardrail


@admin.register(Guardrail)
class GuardrailAdmin(admin.ModelAdmin):
    """Active + retired guardrails on one page. Use the 'is active' filter to
    separate live rules (Yes) from historical/retired ones (No).

    New rules can be added here. guardrail_id must be unique and, if this
    project syncs guardrails from a source-of-truth JSON file via the
    sync_guardrails command, should also be added there — otherwise the next
    sync will soft-delete a rule added only through the admin.
    """

    list_display = (
        "guardrail_id",
        "category",
        "subcategory",
        "action",
        "risk_score",
        "is_active",
    )
    list_filter = ("is_active", "category", "action")
    search_fields = ("guardrail_id", "rule", "category", "subcategory")
    ordering = ("index",)

    fields = (
        "guardrail_id",
        "index",
        "category",
        "subcategory",
        "rule",
        "example",
        "scope",
        "action",
        "risk_score",
        "is_active",
        "created_at",
    )

    # guardrail_id is the key History rows and sync match on, and index
    # drives display order — both are only editable while first creating a
    # rule, then locked. is_active stays managed by sync_guardrails, not
    # hand-edited after creation.
    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ("is_active", "created_at")
        return ("guardrail_id", "index", "is_active", "created_at")

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        if not initial.get("index"):
            last_index = (
                Guardrail.objects.order_by("-index")
                .values_list("index", flat=True)
                .first()
            )
            initial["index"] = (last_index or 0) + 1
        return initial

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Game)
class GameAdmin(admin.ModelAdmin):
    list_display = (
        "game_index",
        "title",
        "game_key",
        "platforms",
        "is_active",
        "created_at",
        "updated_at",
    )

    search_fields = (
        "title",
        "game_key",
        "description",
        "platforms",
        "recommended_for",
        "may_help_with",
        "cognitive_skills",
        "title_en",
        "title_es",
    )

    list_filter = (
        "is_active",
        "platforms",
    )

    ordering = (
        "game_index",
    )

    list_per_page = 50

    readonly_fields = (
        "created_at",
        "updated_at",
        "json_skills",
    )

    fieldsets = (
        (
            "Game Information",
            {
                "fields": (
                    "game_index",
                    "title",
                    "description",
                    "link",
                    "platforms",
                    "is_active",
                )
            },
        ),
        (
            "Recommendations",
            {
                "fields": (
                    "recommended_for",
                    "may_help_with",
                    "cognitive_skills",
                )
            },
        ),
        (
            "JSON Data",
            {
                "fields": (
                    "game_key",
                    "json_skills",
                    "image_icon",
                    "title_en",
                    "title_es",
                    "description_en",
                    "description_es",
                )
            },
        ),
        (
            "Dates",
            {
                "fields": (
                    "created_at",
                    "updated_at",
                )
            },
        ),
    )


# -----------------------------
# Unified user data
# -----------------------------
from django.utils.timesince import timesince

from aiflow.core.database.kpi import _DIM_NAMES as KPI_DIM_NAMES
from aiflow.core.database.user_data import KPI_FIELDS, review_feedback, sync_user
from aiflow.models import (
    UserData,
    UserDataActor,
    UserDataChangeType,
    UserDataFeedback,
    UserDataEvidence,
    UserDataFeedbackStatus,
    UserDataType,
    UserDataVersion,
)

USER_DATA_TYPE_COLORS = {
    "entity_memory": "#417690",
    "kpi_result": "#8e44ad",
    "goal_challenge": "#d35400",
    "smart_event": "#16a085",
    "goal_state": "#c0392b",
    "observation": "#2c3e50",
    "hypothesis": "#7f8c8d",
    "open_loop": "#2980b9",
}
EVIDENCE_STATUS_COLORS = {
    "confirmed": "#27ae60",
    "supported": "#7cb342",
    "hypothesis": "#f39c12",
    "rejected": "#c0392b",
    "unknown": "#95a5a6",
}
FEEDBACK_TYPE_COLORS = {
    "agree": "#27ae60",
    "partially_agree": "#7cb342",
    "disagree": "#c0392b",
    "unsure": "#7f8c8d",
    "correction": "#e67e22",
    "remove": "#8e44ad",
}
FEEDBACK_STATUS_COLORS = {
    "new": "#2980b9",
    "applied": "#27ae60",
    "reviewed": "#7f8c8d",
    "rejected": "#c0392b",
}
ACTOR_COLORS = {"system": "#7f8c8d", "user": "#e67e22", "admin": "#2c3e50"}
CHANGE_TYPE_COLORS = {"created": "#27ae60", "updated": "#2980b9", "archived": "#7f8c8d", "restored": "#16a085"}
KPI_LABELS = {**KPI_DIM_NAMES, "neuroplasticity_score": "Overall NPS"}
USER_EDIT_ROW_STYLE = "background:#fff4e5"


def _badge(label, color):
    return format_html(
        "<span style='background:{};color:#fff;padding:2px 8px;border-radius:10px;"
        "font-size:11px;white-space:nowrap'>{}</span>",
        color, label,
    )


def _actor_badge(actor):
    label = {"user": "✎ User", "admin": "Admin", "system": "System"}.get(actor, actor)
    return _badge(label, ACTOR_COLORS.get(actor, "#555"))


def _when(dt):
    if not dt:
        return "-"
    local = timezone.localtime(dt)
    return format_html(
        "<span title='{}' style='white-space:nowrap'>{}<br><small style='color:#888'>{} ago</small></span>",
        local.isoformat(), local.strftime("%Y-%m-%d %H:%M"), timesince(dt).split(",")[0],
    )


def _humanize(token):
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(token)).replace("_", " ").strip()
    return text[:1].upper() + text[1:].lower()


def _truncate(text, limit):
    return text if len(text) <= limit else text[:limit] + "…"


def _plain(value):
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return ", ".join(_plain(item) for item in value)
    if isinstance(value, dict):
        return "; ".join(f"{_humanize(k)}: {_plain(v)}" for k, v in value.items())
    return str(value)


def _item_label(row):
    if row.data_type == UserDataType.KPI_RESULT:
        return f"KPI calculation {row.key}"
    if row.data_type == UserDataType.SMART_EVENT:
        value = row.value or {}
        when = (value.get("execute_at") or "")[:16].replace("T", " ")
        return f"{_humanize(value.get('event_type') or 'event')} · {when}".strip(" ·")
    return " › ".join(_humanize(part) for part in row.key.split("."))


def _item_cell(row, link=False):
    label = _item_label(row)
    title = _admin_link(row, label) if link else label
    if row.key in label:
        return title
    return format_html("{}<br><small style='color:#888'>{}</small>", title, row.key)


def _kpi_blob_text(blob):
    if not isinstance(blob, dict) or not blob:
        return "—"
    in_range = blob.get("inDesiredRange")
    mark = " ✓" if in_range is True else " ✗" if in_range is False else ""
    return f"{_humanize(blob.get('status') or 'unknown')}{mark}"


def _short(data_type, value, limit=80):
    """One-line text for a value, used in diffs and previews."""
    if data_type == UserDataType.KPI_RESULT and isinstance(value, dict) and "status" in value:
        return _kpi_blob_text(value)
    if isinstance(value, list) and value and all(isinstance(i, dict) and "title" in i for i in value):
        return _truncate(", ".join(str(i["title"]) for i in value), limit)
    return _truncate(_plain(value), limit)


def _readable_kpi(value, compact):
    chips = []
    for field in KPI_FIELDS:
        blob = value.get(field)
        if not blob or blob.get("status") == "insufficient_data":
            continue
        in_range = blob.get("inDesiredRange")
        color = "#27ae60" if in_range is True else "#e67e22" if in_range is False else "#7f8c8d"
        hint = "healthy range" if in_range is True else "development area" if in_range is False else ""
        chips.append(format_html(
            "<div style='margin:2px 0'><b>{}</b>: <span style='color:{}'>{}</span>"
            "<small style='color:#888'>{}</small></div>",
            KPI_LABELS.get(field, _humanize(field)), color, _kpi_blob_text(blob),
            "" if compact or not hint else f" — {hint}",
        ))
    if not chips:
        return mark_safe("<span style='color:#888'>No KPI data</span>")
    return mark_safe("".join(chips))


def _readable_goals(items, compact):
    if compact:
        titles = [str(i.get("title")) if isinstance(i, dict) else _plain(i) for i in items]
        return format_html(
            "<b>{} item(s)</b>: {}", len(items), _truncate(", ".join(titles), 120)
        )
    lines = []
    for item in items:
        if not isinstance(item, dict):
            lines.append(format_html("<li>{}</li>", _plain(item)))
            continue
        confidence = item.get("confidence")
        lines.append(format_html(
            "<li><b>{}</b> {} <small style='color:#888'>{}</small>"
            "<div style='color:#555'>{}</div></li>",
            item.get("title") or "—",
            _badge(_humanize(item["trend"]), "#95a5a6") if item.get("trend") else "",
            f"confidence {confidence}%" if confidence is not None else "",
            item.get("summary") or "",
        ))
    return mark_safe(f"<ul style='margin:0;padding-left:16px'>{''.join(lines)}</ul>")


def _readable_event(value, compact):
    payload = value.get("payload") or {}
    text = payload.get("raw") if isinstance(payload, dict) else None
    head = format_html(
        "<b>{}</b> {} <span style='color:#555'>{}</span>",
        _humanize(value.get("event_type") or "event"),
        _badge(value.get("status") or "-", "#16a085"),
        (value.get("execute_at") or "")[:16].replace("T", " "),
    )
    parts = [head]
    if text:
        parts.append(format_html("<div>“{}”</div>", _truncate(text, 120 if compact else 400)))
    if not compact:
        for label, key in (("Outcome", "outcome"), ("User response", "user_response")):
            if value.get(key):
                parts.append(format_html("<div><small style='color:#888'>{}:</small> {}</div>", label, value[key]))
    return mark_safe("".join(parts))


def _readable(data_type, value, compact=False):
    if value is None:
        return mark_safe("<span style='color:#888'>—</span>")
    if data_type == UserDataType.KPI_RESULT and isinstance(value, dict):
        return _readable_kpi(value, compact)
    if data_type == UserDataType.GOAL_CHALLENGE and isinstance(value, list):
        return _readable_goals(value, compact)
    if data_type == UserDataType.SMART_EVENT and isinstance(value, dict):
        return _readable_event(value, compact)
    return format_html("{}", _truncate(_plain(value), 140) if compact else _plain(value))


def _diff(data_type, old, new, change_type):
    """What a version changed compared with the one before it."""
    if change_type == UserDataChangeType.CREATED:
        return format_html("<i>First value:</i> {}", _readable(data_type, new, compact=True))
    if change_type == UserDataChangeType.ARCHIVED:
        return mark_safe("<i>Removed from the source</i> (last value kept)")

    prefix = "Restored. " if change_type == UserDataChangeType.RESTORED else ""
    arrow = "<span style='color:#c0392b;text-decoration:line-through'>{}</span> → <span style='color:#27ae60'>{}</span>"

    if isinstance(old, dict) and isinstance(new, dict):
        lines = []
        for key in list(dict.fromkeys([*old.keys(), *new.keys()])):
            if old.get(key) == new.get(key):
                continue
            label = KPI_LABELS.get(key) if data_type == UserDataType.KPI_RESULT else None
            old_text, new_text = _short(data_type, old.get(key), 50), _short(data_type, new.get(key), 50)
            if old_text == new_text:
                # Same headline (e.g. KPI status) but the details moved.
                old_text, new_text = "details", "updated"
            lines.append(format_html(
                "<div><b>{}</b>: " + arrow + "</div>", label or _humanize(key), old_text, new_text,
            ))
        return mark_safe(prefix + ("".join(lines) or "No visible change"))

    old_titles = {i.get("title") for i in old if isinstance(i, dict)} if isinstance(old, list) else None
    new_titles = {i.get("title") for i in new if isinstance(i, dict)} if isinstance(new, list) else None
    if old_titles is not None and new_titles is not None and (old_titles or new_titles):
        added, removed = new_titles - old_titles, old_titles - new_titles
        lines = [format_html("<div style='color:#27ae60'>+ {}</div>", t) for t in sorted(added, key=str)]
        lines += [format_html("<div style='color:#c0392b'>− {}</div>", t) for t in sorted(removed, key=str)]
        return mark_safe(prefix + ("".join(lines) or "Same items, details updated (score / trend / evidence)"))

    return format_html(prefix + arrow, _short(data_type, old), _short(data_type, new))


def _value_block(value):
    return format_html(
        "<pre style='margin:0;white-space:pre-wrap;max-height:260px;overflow:auto;"
        "background:#f8f8f8;border:1px solid #ddd;border-radius:4px;padding:6px'>{}</pre>",
        json.dumps(value, indent=2, ensure_ascii=False, default=str),
    )


def _admin_link(obj, label):
    url = reverse(f"admin:{obj._meta.app_label}_{obj._meta.model_name}_change", args=[obj.pk])
    return format_html("<a href='{}'>{}</a>", url, label)


def _overview_url(user_id):
    return reverse("admin:aiflow_userdata_overview", args=[user_id])


def _render_table(headers, rows, row_styles=None):
    head = "".join(f"<th style='text-align:left;padding:6px 8px'>{escape(h)}</th>" for h in headers)
    row_styles = row_styles or [""] * len(rows)
    body = "".join(
        f"<tr style='border-top:1px solid #eee;vertical-align:top;{style}'>"
        + "".join(f"<td style='padding:6px 8px'>{cell}</td>" for cell in row)
        + "</tr>"
        for row, style in zip(rows, row_styles)
    )
    if not rows:
        body = f"<tr><td colspan='{len(headers)}' style='padding:8px;color:#888'>Nothing yet</td></tr>"
    return mark_safe(f"<table style='width:100%;border-collapse:collapse'><thead><tr>{head}</tr></thead>"
                     f"<tbody>{body}</tbody></table>")


def _previous_values(versions):
    """(user_data_id, version) -> value of the version before it, in one query."""
    wanted = Q()
    for version in versions:
        if version.version > 1:
            wanted |= Q(user_data_id=version.user_data_id, version=version.version - 1)
    if not wanted:
        return {}
    return {
        (v.user_data_id, v.version + 1): v.value
        for v in UserDataVersion.objects.filter(wanted).only("user_data_id", "version", "value")
    }


def _version_rows(versions, data_type_of, show_item=False):
    """Render a list of versions (any order) as history table rows."""
    previous = _previous_values(versions)
    rows, styles = [], []
    for v in versions:
        data_type = data_type_of(v)
        cells = [_when(v.created_at)]
        if show_item:
            cells.append(_admin_link(v.user_data, _item_label(v.user_data)))
        cells += [
            f"v{v.version}",
            _badge(v.get_change_type_display(), CHANGE_TYPE_COLORS.get(v.change_type, "#555")),
            _actor_badge(v.changed_by),
            _diff(data_type, previous.get((v.user_data_id, v.version)), v.value, v.change_type),
            escape(v.reason or "-"),
            escape(v.get_source_display()),
            escape(v.session.session_key if v.session else "-"),
        ]
        rows.append(cells)
        styles.append(USER_EDIT_ROW_STYLE if v.changed_by == UserDataActor.USER else "")
    return rows, styles


VERSION_HEADERS = ("When", "Version", "Change", "By", "What changed", "Reason", "Source", "Session")


class UserEditedFilter(admin.SimpleListFilter):
    title = "edited by user"
    parameter_name = "user_edited"

    def lookups(self, request, model_admin):
        return (("yes", "Edited by user"), ("no", "Never edited by user"))

    def queryset(self, request, queryset):
        edited = Q(versions__changed_by=UserDataActor.USER)
        if self.value() == "yes":
            return queryset.filter(edited).distinct()
        if self.value() == "no":
            return queryset.exclude(edited)
        return queryset


class HasFeedbackFilter(admin.SimpleListFilter):
    title = "feedback"
    parameter_name = "has_feedback"

    def lookups(self, request, model_admin):
        return (("open", "Has new (unreviewed) feedback"), ("any", "Has any feedback"), ("none", "No feedback"))

    def queryset(self, request, queryset):
        if self.value() == "open":
            return queryset.filter(feedback__status=UserDataFeedbackStatus.NEW).distinct()
        if self.value() == "any":
            return queryset.filter(feedback__isnull=False).distinct()
        if self.value() == "none":
            return queryset.filter(feedback__isnull=True)
        return queryset


class UserDataFeedbackInline(admin.TabularInline):
    model = UserDataFeedback
    fk_name = "user_data"
    extra = 0
    can_delete = False
    show_change_link = True
    verbose_name_plural = "Feedback and edits on this item"
    fields = ("created_at", "feedback_type", "aspect", "comment", "channel", "data_version", "status")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


class PatternTopicFilter(admin.SimpleListFilter):
    """Patterns, hypotheses and goals by the taxonomy topic they were linked to."""
    title = "taxonomy topic"
    parameter_name = "topic"

    def lookups(self, request, model_admin):
        from aiflow.taxonomy import get_taxonomy
        try:
            return tuple((topic.id, topic.label) for topic in get_taxonomy().topics)
        except Exception:
            return ()

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(value__topic_id=self.value())
        return queryset


class UserDataEvidenceInline(admin.TabularInline):
    """The user's own words behind this item, with a link to the turn."""
    model = UserDataEvidence
    fk_name = "user_data"
    extra = 0
    can_delete = False
    verbose_name_plural = "Evidence: the user's own words"
    fields = ("created_at", "stance", "topic_id", "quote", "turn_link")
    readonly_fields = fields

    @admin.display(description="Turn")
    def turn_link(self, obj):
        if not obj.session_id:
            return f"turn {obj.history_id}" if obj.history_id else "—"
        url = reverse("admin:view_session_history", args=[obj.session_id])
        return format_html('<a href="{}">session history</a> (turn {})', url, obj.history_id or "deleted")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(UserDataDefinition)
class UserDataDefinitionAdmin(admin.ModelAdmin):
    """Every kind of user data with its description, metadata and prompt
    priority, the same for every user. Over the token limit the realtime
    prompt leaves out the lowest priorities first. Changes apply from the
    next session start."""

    list_display = ("kind", "section", "match", "priority", "short_description", "sensitive", "is_active")
    list_display_links = ("match",)
    list_editable = ("priority", "is_active")
    list_filter = ("kind", "section", "is_active")
    search_fields = ("match", "description")
    ordering = ("kind", "section", "match")
    readonly_fields = ("metadata_pretty", "updated_at")
    fields = ("kind", "section", "match", "description", "priority", "is_active", "metadata", "metadata_pretty",
              "updated_at")
    actions = ("sync_from_schema",)

    @admin.display(description="Description")
    def short_description(self, obj):
        return _truncate(obj.description or "—", 90)

    @admin.display(description="Sensitive", boolean=True)
    def sensitive(self, obj):
        return bool((obj.metadata or {}).get("sensitive"))

    @admin.display(description="Metadata")
    def metadata_pretty(self, obj):
        return format_html("<pre style='margin:0'>{}</pre>",
                           json.dumps(obj.metadata or {}, indent=2, ensure_ascii=False))

    @admin.action(description="Add missing definitions and refresh metadata (from the schema)")
    def sync_from_schema(self, request, queryset):
        from aiflow.core.database.user_data_definitions import sync_user_data_definitions

        counts = sync_user_data_definitions()
        self.message_user(request, f"Created {counts['created']}, updated {counts['updated']}.")


@admin.register(UserData)
class UserDataAdmin(admin.ModelAdmin):
    list_display = (
        "user_link",
        "type_badge",
        "item",
        "current_value",
        "evidence_badge",
        "topic",
        "last_change",
        "user_edits",
        "feedback_count",
        "state",
    )
    list_display_links = ("item",)
    list_filter = (
        "data_type", "evidence_status", "layer", PatternTopicFilter, UserEditedFilter, HasFeedbackFilter,
        "is_active", "updated_at", "source",
    )

    @admin.display(description="Topic")
    def topic(self, obj):
        value = obj.value if isinstance(obj.value, dict) else {}
        topic_id = value.get("topic_id")
        if not topic_id:
            return "—"
        pattern = value.get("pattern_type")
        return f"{topic_id}" + (f" · {pattern.replace('_', ' ')}" if pattern else "")
    search_fields = ("user__username", "user__email", "key")
    search_help_text = "Search by username, email or item key (e.g. professional.job)"
    list_select_related = ("user",)
    list_per_page = 50
    ordering = ("-updated_at",)
    actions = ("resync_users",)
    inlines = (UserDataEvidenceInline, UserDataFeedbackInline)

    readonly_fields = (
        "summary", "history_table", "source", "source_ref", "session", "created_at", "value_pretty",
        "layer", "evidence_status", "confidence", "half_life_days", "aspect_status", "status_changed_at",
    )
    fieldsets = (
        ("Latest", {"fields": ("summary",)}),
        ("Evidence", {"fields": (
            "layer", "evidence_status", "confidence", "half_life_days", "aspect_status", "status_changed_at",
        )}),
        ("History — what changed, when and by whom (newest first)", {"fields": ("history_table",)}),
        ("Where it came from", {"fields": ("source", "source_ref", "session", "created_at")}),
        ("Raw value (JSON)", {"classes": ("collapse",), "fields": ("value_pretty",)}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _feedback_count=Count("feedback", distinct=True),
            _open_feedback=Count("feedback", filter=Q(feedback__status=UserDataFeedbackStatus.NEW), distinct=True),
            _user_edits=Count("versions", filter=Q(versions__changed_by=UserDataActor.USER), distinct=True),
        )

    def get_urls(self):
        return [
            path(
                "user/<int:user_id>/overview/",
                self.admin_site.admin_view(self.overview_view),
                name="aiflow_userdata_overview",
            ),
        ] + super().get_urls()

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        # History and feedback hang off this row; items are archived instead.
        return False

    # ---- changelist columns ----

    @admin.display(description="User", ordering="user__username")
    def user_link(self, obj):
        return format_html(
            "<a href='{}' title='Open this user’s data overview'>{}</a><br><small style='color:#888'>#{}</small>",
            _overview_url(obj.user_id), obj.user.username, obj.user_id,
        )

    @admin.display(description="Type", ordering="data_type")
    def type_badge(self, obj):
        return _badge(obj.get_data_type_display(), USER_DATA_TYPE_COLORS.get(obj.data_type, "#555"))

    @admin.display(description="Item", ordering="key")
    def item(self, obj):
        return _item_cell(obj)

    @admin.display(description="Current value")
    def current_value(self, obj):
        return _readable(obj.data_type, obj.value, compact=True)

    @admin.display(description="Evidence", ordering="evidence_status")
    def evidence_badge(self, obj):
        return _badge(obj.get_evidence_status_display(), EVIDENCE_STATUS_COLORS.get(obj.evidence_status, "#555"))

    @admin.display(description="Last change", ordering="updated_at")
    def last_change(self, obj):
        if not obj.is_active:
            what = "Archived"
        elif obj.version == 1:
            what = "Created"
        else:
            what = "Updated"
        return format_html(
            "{} v{} {}<br>{}", what, obj.version, _actor_badge(obj.last_changed_by), _when(obj.updated_at),
        )

    @admin.display(description="User edits", ordering="_user_edits")
    def user_edits(self, obj):
        if not obj._user_edits:
            return "-"
        return _badge(f"✎ {obj._user_edits}", ACTOR_COLORS["user"])

    @admin.display(description="Feedback", ordering="_feedback_count")
    def feedback_count(self, obj):
        if not obj._feedback_count:
            return "-"
        url = reverse("admin:aiflow_userdatafeedback_changelist") + f"?user_data__id__exact={obj.pk}"
        new = format_html(" {}", _badge(f"{obj._open_feedback} new", FEEDBACK_STATUS_COLORS["new"])) \
            if obj._open_feedback else ""
        return format_html("<a href='{}'>{}</a>{}", url, obj._feedback_count, new)

    @admin.display(description="State", ordering="is_active")
    def state(self, obj):
        return _badge("Active", "#27ae60") if obj.is_active else _badge("Archived", "#7f8c8d")

    # ---- change view ----

    @admin.display(description="")
    def summary(self, obj):
        last = obj.versions.order_by("-version").first()
        reason = format_html(" — “{}”", last.reason) if last and last.reason else ""
        return format_html(
            "<div style='font-size:14px;line-height:1.6'>"
            "<div>{} <b style='font-size:16px'>{}</b> <small style='color:#888'>{}</small> {}</div>"
            "<div>User: <a href='{}'>{} (#{})</a> · <a href='{}'>open this user's data overview</a></div>"
            "<div style='margin:10px 0;padding:10px;border:1px solid #e6e8ef;border-radius:8px;background:#fff'>{}</div>"
            "<div>Last change: <b>{} v{}</b> by {} on {}{}</div>"
            "<div>Edited by the user {} time(s) · {} feedback item(s)</div>"
            "</div>",
            _badge(obj.get_data_type_display(), USER_DATA_TYPE_COLORS.get(obj.data_type, "#555")),
            _item_label(obj), obj.key,
            _badge("Active", "#27ae60") if obj.is_active else _badge("Archived", "#7f8c8d"),
            reverse("admin:auth_user_change", args=[obj.user_id]), obj.user.username, obj.user_id,
            _overview_url(obj.user_id),
            _readable(obj.data_type, obj.value),
            last.get_change_type_display() if last else "-", obj.version, _actor_badge(obj.last_changed_by),
            timezone.localtime(obj.updated_at).strftime("%Y-%m-%d %H:%M"), reason,
            obj.versions.filter(changed_by=UserDataActor.USER).count(), obj.feedback.count(),
        )

    @admin.display(description="")
    def history_table(self, obj):
        versions = list(obj.versions.select_related("session").order_by("-version"))
        rows, styles = _version_rows(versions, lambda v: obj.data_type)
        legend = mark_safe(
            f"<p style='margin:0 0 6px;color:#888'><span style='{USER_EDIT_ROW_STYLE};padding:0 6px'>"
            "highlighted</span> rows are changes made by the user.</p>"
        )
        return legend + _render_table(VERSION_HEADERS, rows, styles)

    @admin.display(description="Value")
    def value_pretty(self, obj):
        return _value_block(obj.value)

    @admin.action(description="Resync selected users from source tables")
    def resync_users(self, request, queryset):
        user_ids = sorted(set(queryset.values_list("user_id", flat=True)))
        for user_id in user_ids:
            sync_user(user_id)
        self.message_user(request, f"Resynced {len(user_ids)} user(s).")

    # ---- per-user overview ----

    def overview_view(self, request, user_id):
        if not self.has_view_permission(request):
            raise PermissionDenied
        user = get_object_or_404(User, pk=user_id)
        items = list(
            UserData.objects.filter(user=user)
            .annotate(
                _feedback_count=Count("feedback", distinct=True),
                _user_edits=Count("versions", filter=Q(versions__changed_by=UserDataActor.USER), distinct=True),
            )
            .order_by("-updated_at")
        )

        sections = []
        for data_type, label in UserDataType.choices:
            typed = [row for row in items if row.data_type == data_type]
            if data_type == UserDataType.KPI_RESULT:
                typed.sort(key=lambda row: row.key, reverse=True)

            def item_rows(rows):
                return [
                    [
                        _item_cell(row, link=True),
                        _readable(row.data_type, row.value),
                        self.last_change(row),
                        _badge(f"✎ {row._user_edits}", ACTOR_COLORS["user"]) if row._user_edits else "-",
                        row._feedback_count or "-",
                    ]
                    for row in rows
                ]

            active = [row for row in typed if row.is_active]
            archived = [row for row in typed if not row.is_active]
            headers = ("Item", "Current value", "Last change", "User edits", "Feedback")
            sections.append({
                "label": label,
                "color": USER_DATA_TYPE_COLORS.get(data_type, "#555"),
                "count": len(active),
                "last_updated": max((row.updated_at for row in typed), default=None),
                "table": _render_table(headers, item_rows(active)),
                "archived_count": len(archived),
                "archived_table": _render_table(headers, item_rows(archived)) if archived else "",
            })

        types = {row.pk: row.data_type for row in items}
        recent = list(
            UserDataVersion.objects.filter(user_data__user=user)
            .select_related("user_data", "session")
            .order_by("-created_at", "-version")[:40]
        )
        recent_rows, recent_styles = _version_rows(recent, lambda v: types[v.user_data_id], show_item=True)

        user_versions = list(
            UserDataVersion.objects.filter(user_data__user=user, changed_by=UserDataActor.USER)
            .select_related("user_data", "session")
            .order_by("-created_at")[:50]
        )
        edit_rows, _ = _version_rows(user_versions, lambda v: types[v.user_data_id], show_item=True)

        feedback = list(
            UserDataFeedback.objects.filter(user=user)
            .select_related("user_data", "session", "reviewed_by")
            .order_by("-created_at")[:100]
        )
        feedback_rows = [
            [
                _when(fb.created_at),
                _admin_link(fb.user_data, _item_label(fb.user_data)),
                _badge(fb.get_feedback_type_display(), FEEDBACK_TYPE_COLORS.get(fb.feedback_type, "#555")),
                escape(fb.aspect or "-"),
                escape(fb.comment or "-"),
                format_html("<small>v{}</small> {}", fb.data_version,
                            _readable(fb.user_data.data_type, fb.value_snapshot, compact=True)),
                escape(fb.get_channel_display()),
                escape(fb.session.session_key if fb.session else "-"),
                _admin_link(fb, _badge(fb.get_status_display(), FEEDBACK_STATUS_COLORS.get(fb.status, "#555"))),
            ]
            for fb in feedback
        ]

        context = dict(
            self.admin_site.each_context(request),
            title=f"User data — {user.username}",
            subject=user,
            stats={
                "items": sum(1 for row in items if row.is_active),
                "last_updated": max((row.updated_at for row in items), default=None),
                "user_edits": len(user_versions),
                "feedback": len(feedback),
                "open_feedback": sum(1 for fb in feedback if fb.status == UserDataFeedbackStatus.NEW),
            },
            sections=sections,
            recent_table=_render_table(
                ("When", "Item", "Version", "Change", "By", "What changed", "Reason", "Source", "Session"),
                recent_rows, recent_styles,
            ),
            edits_table=_render_table(
                ("When", "Item", "Version", "Change", "By", "What changed", "Reason", "Source", "Session"),
                edit_rows,
            ),
            feedback_table=_render_table(
                ("When", "Item", "Feedback", "About", "Comment", "Value the user saw", "Channel", "Session", "Status"),
                feedback_rows,
            ),
            changelist_url=reverse("admin:aiflow_userdata_changelist") + f"?user__id__exact={user.pk}",
            feedback_url=reverse("admin:aiflow_userdatafeedback_changelist") + f"?user__id__exact={user.pk}",
            user_edit_row_style=USER_EDIT_ROW_STYLE,
        )
        return render(request, "admin/user_data_overview.html", context)


@admin.register(UserDataFeedback)
class UserDataFeedbackAdmin(admin.ModelAdmin):
    list_display = (
        "when",
        "user_link",
        "item_link",
        "feedback_badge",
        "aspect",
        "comment_short",
        "value_seen",
        "how",
        "status_badge",
    )
    list_filter = ("status", "feedback_type", "channel", "user_data__data_type", "created_at")
    search_fields = ("user__username", "user__email", "comment", "aspect", "user_data__key")
    list_select_related = ("user", "user_data", "session", "reviewed_by")
    date_hierarchy = "created_at"
    list_per_page = 50
    ordering = ("-created_at",)
    actions = ("mark_reviewed", "mark_rejected")

    readonly_fields = (
        "user_link", "item_link", "feedback_type", "aspect", "comment", "suggested_value_pretty",
        "channel", "session", "created_at", "data_version", "value_then", "value_now",
        "resulting_version", "reviewed_by", "reviewed_at",
    )
    fieldsets = (
        ("Feedback", {"fields": ("user_link", "item_link", "feedback_type", "aspect", "comment", "suggested_value_pretty")}),
        ("How and when", {"fields": ("channel", "session", "created_at")}),
        ("Value the user reacted to vs now", {"fields": ("data_version", "value_then", "value_now", "resulting_version")}),
        ("Review", {"fields": ("status", "review_note", "reviewed_by", "reviewed_at")}),
    )

    def has_add_permission(self, request):
        return False

    @admin.display(description="When", ordering="created_at")
    def when(self, obj):
        return _when(obj.created_at)

    @admin.display(description="User", ordering="user__username")
    def user_link(self, obj):
        return format_html("<a href='{}'>{}</a> <small style='color:#888'>#{}</small>",
                           _overview_url(obj.user_id), obj.user.username, obj.user_id)

    @admin.display(description="Item")
    def item_link(self, obj):
        row = obj.user_data
        return format_html(
            "{} {}", _badge(row.get_data_type_display(), USER_DATA_TYPE_COLORS.get(row.data_type, "#555")),
            _admin_link(row, _item_label(row)),
        )

    @admin.display(description="Feedback", ordering="feedback_type")
    def feedback_badge(self, obj):
        return _badge(obj.get_feedback_type_display(), FEEDBACK_TYPE_COLORS.get(obj.feedback_type, "#555"))

    @admin.display(description="Status", ordering="status")
    def status_badge(self, obj):
        badge = _badge(obj.get_status_display(), FEEDBACK_STATUS_COLORS.get(obj.status, "#555"))
        if obj.status == UserDataFeedbackStatus.APPLIED and obj.resulting_version:
            return format_html("{}<br><small>→ v{}</small>", badge, obj.resulting_version)
        if obj.reviewed_by:
            return format_html("{}<br><small style='color:#888'>by {}</small>", badge, obj.reviewed_by)
        return badge

    @admin.display(description="Comment")
    def comment_short(self, obj):
        return _truncate(obj.comment or "-", 100)

    @admin.display(description="Value the user saw")
    def value_seen(self, obj):
        return format_html("<small>v{}</small> {}", obj.data_version,
                           _readable(obj.user_data.data_type, obj.value_snapshot, compact=True))

    @admin.display(description="How", ordering="channel")
    def how(self, obj):
        return format_html("{}<br><small style='color:#888'>{}</small>", obj.get_channel_display(),
                           obj.session.session_key if obj.session else "no session")

    @admin.display(description="Suggested value")
    def suggested_value_pretty(self, obj):
        if obj.suggested_value is None:
            return "-"
        return _readable(obj.user_data.data_type, obj.suggested_value)

    @admin.display(description="Value at feedback time")
    def value_then(self, obj):
        return _readable(obj.user_data.data_type, obj.value_snapshot)

    @admin.display(description="Current value")
    def value_now(self, obj):
        row = obj.user_data
        state = "" if row.is_active else " (archived)"
        return format_html("<b>v{}{}</b><div>{}</div>", row.version, state, _readable(row.data_type, row.value))

    def save_model(self, request, obj, form, change):
        if change and "status" in form.changed_data:
            review_feedback(obj, obj.status, request.user, obj.review_note)
            return
        super().save_model(request, obj, form, change)

    def _bulk_review(self, request, queryset, status):
        count = 0
        for feedback in queryset:
            review_feedback(feedback, status, request.user)
            count += 1
        self.message_user(request, f"Updated {count} feedback item(s).")

    @admin.action(description="Mark selected as reviewed")
    def mark_reviewed(self, request, queryset):
        self._bulk_review(request, queryset, UserDataFeedbackStatus.REVIEWED)

    @admin.action(description="Mark selected as rejected")
    def mark_rejected(self, request, queryset):
        self._bulk_review(request, queryset, UserDataFeedbackStatus.REJECTED)


@admin.register(UserDataVersion)
class UserDataVersionAdmin(admin.ModelAdmin):
    list_display = (
        "when",
        "user_link",
        "item_link",
        "version",
        "change_badge",
        "changed_by_badge",
        "what_changed",
        "reason",
    )
    list_filter = ("changed_by", "change_type", "user_data__data_type", "source", "created_at")
    search_fields = ("user_data__user__username", "user_data__key", "reason")
    list_select_related = ("user_data", "user_data__user", "session")
    date_hierarchy = "created_at"
    list_per_page = 50
    ordering = ("-created_at", "-version")
    readonly_fields = (
        "item_link", "version", "change_type", "changed_by", "source", "source_ref",
        "reason", "session", "created_at", "what_changed", "value_readable", "value_pretty",
    )
    exclude = ("user_data", "value")

    def get_changelist_instance(self, request):
        changelist = super().get_changelist_instance(request)
        # One query for all "what changed" cells on the page.
        self._previous = _previous_values(list(changelist.result_list))
        return changelist

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="When", ordering="created_at")
    def when(self, obj):
        return _when(obj.created_at)

    @admin.display(description="User", ordering="user_data__user__username")
    def user_link(self, obj):
        return format_html("<a href='{}'>{}</a>", _overview_url(obj.user_data.user_id), obj.user_data.user.username)

    @admin.display(description="Item")
    def item_link(self, obj):
        row = obj.user_data
        return _admin_link(row, _item_label(row))

    @admin.display(description="Change", ordering="change_type")
    def change_badge(self, obj):
        return _badge(obj.get_change_type_display(), CHANGE_TYPE_COLORS.get(obj.change_type, "#555"))

    @admin.display(description="By", ordering="changed_by")
    def changed_by_badge(self, obj):
        return _actor_badge(obj.changed_by)

    @admin.display(description="What changed")
    def what_changed(self, obj):
        previous = getattr(self, "_previous", None)
        if previous is None or (obj.user_data_id, obj.version) not in previous:
            previous = _previous_values([obj])
        return _diff(obj.user_data.data_type, previous.get((obj.user_data_id, obj.version)), obj.value, obj.change_type)

    @admin.display(description="Value")
    def value_readable(self, obj):
        return _readable(obj.user_data.data_type, obj.value)

    @admin.display(description="Raw value (JSON)")
    def value_pretty(self, obj):
        return _value_block(obj.value)


CHAT_MESSAGE_COLORS = {"user": "#2563eb", "bot": "#6d28d9", "tool": "#16a34a", "error": "#dc2626"}


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ("created_at", "type_badge", "session_link", "turn_id", "summary")
    list_filter = ("message_type", "tool_name", "error_code", "created_at")
    search_fields = ("session__session_key", "user__username", "content", "tool_name", "error_code")
    list_select_related = ("session",)
    date_hierarchy = "created_at"
    list_per_page = 50
    ordering = ("-created_at",)
    readonly_fields = [field.name for field in ChatMessage._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Type", ordering="message_type")
    def type_badge(self, obj):
        return _badge(obj.get_message_type_display(), CHAT_MESSAGE_COLORS.get(obj.message_type, "#555"))

    @admin.display(description="Session", ordering="session__session_key")
    def session_link(self, obj):
        url = reverse("admin:view_session_history", args=[obj.session_id])
        return format_html("<a href='{}'>{}</a>", url, obj.session.session_key)

    @admin.display(description="Message")
    def summary(self, obj):
        if obj.message_type == ChatMessageType.TOOL:
            return f"{obj.tool_name} ({obj.metadata.get('status', '-')})"
        if obj.message_type == ChatMessageType.ERROR:
            return f"{obj.error_code}: {obj.content[:100]}"
        return obj.content[:120] + ("…" if len(obj.content) > 120 else "")
