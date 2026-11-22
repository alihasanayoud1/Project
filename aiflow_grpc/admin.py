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
    Game
)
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
@admin.register(UserSession)
class UserSessionAdmin(UserIdMixin, admin.ModelAdmin):
    list_display = (
        "session_key",
        "user_id_display",
        "status",
        "duration",
        "real_duration",
        "last_interaction",
        "is_ready_for_analysis",
        "idle_session",
        "created_at",
        "disactivate_at",
        "expired_at",
        "view_static_link",
        "view_history_link",
    )
    show_full_result_count = False
    readonly_fields = ("created_at",)
    search_fields = ("user__username", "user__id", "session_key")

    change_list_template = "admin/usersession_changelist.html"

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
        logs_error = Log.objects.filter(session=session, log_type="Realtime").order_by("-created_at")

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
        "user_id_display",
        "response2_tree",
        "created_at",
        "linked_sessions",
    )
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
    separate live rules (Yes) from historical/retired ones (No)."""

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

    # Editable content vs. read-only identity/managed fields.
    # guardrail_id is the key History rows and sync match on — keep it fixed.
    # is_active is managed by the sync_guardrails command, not hand-edited here.
    readonly_fields = ("guardrail_id", "index", "is_active", "created_at")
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

    def has_add_permission(self, request):
        return False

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