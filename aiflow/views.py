import os
import tempfile
import logging
import warnings
from datetime import timedelta
from collections import defaultdict
from aiflow.core.database import create_log
from django.utils.dateparse import parse_datetime

from openai import OpenAI

from django.shortcuts import render
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils.dateparse import parse_date
from django.utils import timezone
from django.contrib.auth.decorators import login_required
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView
from django.db.models import Q, Prefetch

from rest_framework import status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import MultiPartParser, FormParser

from aiflow.models import (
    Log,
    Analysis,
    History,
    UserSession,
    UserProfile,
    KpiResult,
    Emotion,
    SessionTopic,
)

from aiflow.serializers import (
    TraitFocusStatusSerializer,
    UserSessionAnalyzeSerializer,
    turn_text_messages_prefetch,
    AnalysisSerializer,
    UserManageSerializer,
    AnalysisFilterSerializer,
    AnalysisByUserSerializer,
    KpiResultsSerializer,
    SessionTopicsFilterSerializer,
    SessionTopicsSerializer,
    SmartEventFilterSerializer,
    SmartEventUserDataSerializer,
    UserEntityMemoryFilterSerializer,
    ANALYSIS_MAP,
    ALL_ANALYSIS_KEYS,
    ANALYSIS_KEY_TO_NAMES,
    ANALYSIS_TYPES,
)

from aiflow.utils.analyze_session import analyze_single_session
from aiflow.utils.audio_convert import pcm_to_wav
from aiflow.utils.preaper_data import prepare_games_json, save_jsonl
from aiflow.core.emotion_helpers import (
    classify_emotion,
    detect_emotion_pattern,
    has_asked_about_emotion_class,
    get_emotion_prompt,
    send_emotion_prompt
)
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from aiflow.core.database.users import create_user, update_user, delete_user
from aiflow.core.database.user_data import entity_memory_view, smart_event_rows, smart_event_view
from aiflow.consumers.utils.ws_auth import (
    WS_AUTH_ADMIN_TOKEN,
    extract_admin_token,
    revoke_ws_token_cache,
)
from aiflow.workflow.prompts.version import prompt_module

EMOTION_POSITIVE_PROMPT = prompt_module("emotion").EMOTION_POSITIVE_PROMPT
EMOTION_NEGATIVE_PROMPT = prompt_module("emotion").EMOTION_NEGATIVE_PROMPT

warnings.simplefilter("always") 


logger = logging.getLogger(__name__)
class CustomLoginView(LoginView):
    template_name = "login.html"

    def form_valid(self, form):
        response = super().form_valid(form)

        user_id = self.request.user.id
        redirect_url = self.get_success_url()

        return HttpResponseRedirect(f"{redirect_url}?user_id={user_id}")

@login_required
@csrf_exempt
def index(request):
    return render(request, "index.html")

def history_audio(request, pk, field):
    obj = History.objects.get(pk=pk)
    audio_data = getattr(obj, field, None)

    if not audio_data:
        return HttpResponse("No audio", status=404)

    wav_bytes = pcm_to_wav(audio_data)
    return HttpResponse(wav_bytes, content_type="audio/wav")

class SessionPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100

class UserSessionAnalyzeAPI(APIView):
    permission_classes = [AllowAny]

    def get(self, request, user_id):
        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({"error": "User not found"}, status=404)

        session_id = request.GET.get("session_id")
        sessions = UserSession.objects.filter(user=user).order_by("-created_at")

        if session_id:
            try:
                session = sessions.get(session_key=session_id)
            except UserSession.DoesNotExist:
                return Response({
                    "session_id": session_id,
                    "status": "invalid_session_id",
                    "message" : "session not found",
                    "session_analyze": {}
                }, status=200)

            analysis = analyze_single_session(session_id)

            if analysis["status"] == "rejected":
                return Response([{
                    "session_id":session_id,
                    "status": "rejected",
                    "message": "Conversation is not sufficient for analysis",
                    "session_analyze": {}
                }], status=200)
            
            if analysis["status"] == "error":
                return Response([{
                    "session_id": session_id,
                    "status": "error",
                    "message": analysis.get("message", "An unexpected error occurred during analysis"),
                    "session_analyze": {}
                }], status=200)

            serializer = UserSessionAnalyzeSerializer(session)
            data = serializer.data
            data["session_analyze"] = analysis["data"]
            data["status"]= "success"
            data["message"] = "Session analyzed successfully"

            return Response(data)


        sessions = sessions.exclude(session_analyze={})

        date_from = request.GET.get("from")
        date_to = request.GET.get("to")

        if date_from:
            sessions = sessions.filter(created_at__date__gte=parse_date(date_from))
        if date_to:
            sessions = sessions.filter(created_at__date__lte=parse_date(date_to))

        # Prefetch each page's history in one query instead of letting
        # UserSessionAnalyzeSerializer.get_history fire one per session
        # (Sentry's N+1 report on this endpoint).
        sessions = sessions.prefetch_related(
            Prefetch(
                "history_set",
                queryset=History.objects.filter(is_harmful=False)
                .order_by("created_at")
                .prefetch_related(turn_text_messages_prefetch()),
            )
        )

        paginator = SessionPagination()
        result_page = paginator.paginate_queryset(sessions, request)
        serializer = UserSessionAnalyzeSerializer(result_page, many=True)
        return paginator.get_paginated_response(serializer.data)

class SessionAnalyzeAPI(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        session_id = request.GET.get("session_id")
        if not session_id:
            return Response([{
                "session_id": None,
                "status": "missing",
                "message": "session_id parameter is required",
                "session_analyze": {}
            }], status=400)

        try:
            session = UserSession.objects.get(session_key=session_id)
        except UserSession.DoesNotExist:
            return Response([{
                "session_id": session_id,
                "status": "invalid_session_id",
                "message": "Session not found",
                "session_analyze": {}
            }], status=404)

        analysis = analyze_single_session(session_id)

        if analysis["status"] == "rejected":
            return Response([{
                "session_id": session_id,
                "status": "rejected",
                "message": "Conversation is not sufficient for analysis",
                "session_analyze": {}
            }], status=400)

        if analysis["status"] == "error":
            return Response([{
                "session_id": session_id,
                "status": "error",
                "message": analysis.get("message", "An unexpected error occurred during analysis"),
                "session_analyze": {}
            }], status=500)

        serializer = UserSessionAnalyzeSerializer(session)
        data = serializer.data
        data["session_analyze"] = analysis["data"]
        data["status"] = "success"
        data["message"] = "Session analyzed successfully"

        return Response([data], status=200)

class UploadFileView(APIView):
    permission_classes = [AllowAny]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        global VECTOR_STORE_ID

        if "file" not in request.FILES:
            return Response({"error": "No file uploaded"}, status=400)

        uploaded_file = request.FILES["file"]
        lang = request.data.get("lang", "en")

        tmp_dir = tempfile.gettempdir()
        json_path = os.path.join(tmp_dir, uploaded_file.name)

        with open(json_path, "wb") as f:
            for chunk in uploaded_file.chunks():
                f.write(chunk)

        docs = prepare_games_json(json_path, lang=lang)

        jsonl_path = json_path.replace(".json", "_prepared.json")
        save_jsonl(docs, jsonl_path)

        if not VECTOR_STORE_ID:
            vs = client.vector_stores.create(
                name="Games Vector Store",
                metadata={"type": "games", "source": "json"}
            )
            VECTOR_STORE_ID = vs.id

        with open(jsonl_path, "rb") as f:
            client.vector_stores.files.upload_and_poll(
                vector_store_id=VECTOR_STORE_ID,
                file=f
            )

        os.remove(json_path)
        os.remove(jsonl_path)

        return Response({
            "message": "JSON indexed successfully",
            "vector_store_id": VECTOR_STORE_ID,
            "documents_count": len(docs)
        })

class SearchVectorView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        global VECTOR_STORE_ID

        query = request.data.get("query")
        if not query:
            return Response({"error": "Query is required"}, status=status.HTTP_400_BAD_REQUEST)

        if not VECTOR_STORE_ID:
            return Response({"error": "No vector store ID found"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            results = client.vector_stores.search(
                vector_store_id=VECTOR_STORE_ID,
                query=query,
            )

            simplified_results = []
            for item in results:
                for content_item in item.content:
                    text = ""
                    for block in content_item:
                        if block[0] == "text":
                            text = block[1]
                            
                    simplified_results.append({
                        "text": text,
                        "file": item.filename,  
                        "score": item.score
                    })

            return Response({
                "query": query,
                "results": simplified_results
            })

        except Exception as e:
            logger.error(f"❌ Error: {e}")
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

def custom_404(request, exception=None):
    return JsonResponse({
        "success": False,
        "error": "Route not found",
        "path": request.path
    }, status=404)



ANALYSIS_TYPE_DOC = (
    " | ".join(ANALYSIS_TYPES)
    + " (daily = nightly batch over the day's sessions; session_close = one session, run when it closed)"
)


class AnalysisPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100


class AdminAnalysisListAPI(APIView):
    permission_classes = [AllowAny]

    # analysisKey -> every raw Analysis.name that resolves to it (e.g.
    # Goals_Challenges also covers historical "Profiling" rows). Derived from
    # the same ANALYSIS_MAP the serializers use, so filtering and grouping can
    # never drift out of sync with each other again.
    ANALYSIS_NAME_MAP = ANALYSIS_KEY_TO_NAMES
    ALL_KEYS = ALL_ANALYSIS_KEYS

    def post(self, request):

        serializer = AnalysisFilterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        validated = serializer.validated_data

        user_id = validated.get("user_id")
        date_from = validated.get("date_from")
        date_to = validated.get("date_to")
        analysis_keys = validated.get("analysis_keys")

        queryset = Analysis.objects.all().order_by("-created_at")

        if user_id:
            queryset = queryset.filter(user_id=user_id)

        if date_from:
            queryset = queryset.filter(created_at__date__gte=date_from)

        if date_to:
            queryset = queryset.filter(created_at__date__lte=date_to)

        if analysis_keys:
            analysis_names = [
                name
                for key in analysis_keys
                for name in self.ANALYSIS_NAME_MAP.get(key, [])
            ]

            queryset = queryset.filter(name__in=analysis_names)

        paginator = AnalysisPagination()
        result_page = paginator.paginate_queryset(queryset, request)

        serializer = AnalysisSerializer(result_page, many=True)
        data = serializer.data

        grouped = defaultdict(lambda: defaultdict(list))

        for item in data:
            u_id = item["userId"]
            key = item["analysisKey"]

            grouped[u_id][key].append(item)

        users_result = []
        for u_id, analyses in grouped.items():
            for k in self.ALL_KEYS:
                analyses.setdefault(k, [])

            users_result.append({
                "userId": u_id,
                "analyses": analyses
            }) 
        return Response({
            "_meta": {
                "description": "Canonical shapes for Kaion AI flow analyses.",
                "types": {
                    "analysisKey": "BRAIN_DOMINANCE | MINDSET | INTEGRATIVE_REASONING | SELF_AWARENESS | TONE_MIND | Goals_Challenges",
                    "analysisType": ANALYSIS_TYPE_DOC,
                    "frequency": "LOW | MODERATE | HIGH",
                    "leafMetric": "{ score: number, evidenceExamples: string[], frequency: string }"
                }
            },
            "version": "1",
            "analysisKindMap": dict(ANALYSIS_MAP),
            "pagination": {
                "count": paginator.page.paginator.count,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
            },
            "users": users_result
        })
    

class AnalysesByUsersAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        user_ids = request.data.get("user_ids", [])
        emails = request.data.get("emails", [])
        date_from = request.data.get("date_from")
        date_to = request.data.get("date_to")
        analysis_keys = request.data.get("analysis_keys", [])

        if not user_ids and not emails:
            return Response(
                {"detail": "Provide at least one user_id or email."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        filter_q = Q()

        if user_ids:
            filter_q |= Q(user_id__in=user_ids)

        for email in emails:
            filter_q |= Q(user__email__iexact=email)

        queryset = (
            Analysis.objects
            .filter(filter_q)
            .select_related("user")
            .prefetch_related(
                Prefetch(
                    "sessions",
                    queryset=UserSession.objects.only("id", "session_key"),
                    to_attr="prefetched_sessions",
                )
            )
            .order_by("user_id", "-created_at")
        )

        if date_from:
            queryset = queryset.filter(created_at__date__gte=date_from)

        if date_to:
            queryset = queryset.filter(created_at__date__lte=date_to)

        if not date_from and not date_to:
            queryset = queryset.filter(
                created_at__gte=timezone.now() - timedelta(days=30)
            )

        serializer = AnalysisByUserSerializer(queryset, many=True)

        grouped = defaultdict(
            lambda: {
                "email": None,
                "analyses": defaultdict(list),
            }
        )

        for item in serializer.data:
            user_id = item["userId"]
            grouped[user_id]["email"] = item["email"]
            grouped[user_id]["analyses"][item["analysisKey"]].append(item)

        users_result = []

        for user_id, user_data in grouped.items():
            for key in ALL_ANALYSIS_KEYS:
                user_data["analyses"].setdefault(key, [])

            users_result.append(
                {
                    "userId": user_id,
                    "email": user_data["email"],
                    "analyses": dict(user_data["analyses"]),
                }
            )

        return Response(
            {
                "_meta": {
                    "description": "Canonical shapes for Kaion AI flow analyses.",
                    "types": {
                        "analysisKey": "BRAIN_DOMINANCE | MINDSET | INTEGRATIVE_REASONING | SELF_AWARENESS | TONE_MIND | Goals_Challenges",
                        "analysisType": ANALYSIS_TYPE_DOC,
                        "frequency": "LOW | MODERATE | HIGH",
                        "leafMetric": "{ score: number, evidenceExamples: string[], frequency: string }",
                    },
                },
                "version": "1",
                "analysisKindMap": dict(ANALYSIS_MAP),
                "users": users_result,
            }
        )

class RevokeWsTokenCacheAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        admin_header = request.headers.get("Authorization", "")
        bearer = extract_admin_token(admin_header)
        if not WS_AUTH_ADMIN_TOKEN or bearer != WS_AUTH_ADMIN_TOKEN:
            return Response({"detail": "Forbidden"}, status=status.HTTP_403_FORBIDDEN)

        token = request.data.get("token", "")
        token_hash = request.data.get("token_hash", "")
        result = revoke_ws_token_cache(raw_token=token, token_hash=token_hash)
        if result == "deleted":
            return Response({"status": "deleted"}, status=status.HTTP_200_OK)
        return Response({"status": "not_found"}, status=status.HTTP_200_OK)

class SessionTopicsAPI(APIView):
    """Taxonomy classification (session topics) for another service to consume.

    Filterable per user, optionally to one session, and to a date range on
    the session's created_at -- mirrors UserSessionAnalyzeAPI's date params.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        serializer = SessionTopicsFilterSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        user_id = validated["user_id"]
        session_id = validated.get("session_id")
        date_from = validated.get("date_from")
        date_to = validated.get("date_to")

        sessions = (
            UserSession.objects.filter(user_id=user_id, topics__isnull=False)
            .distinct()
            .order_by("-created_at")
            # Ordering baked into the Prefetch so SessionTopicsSerializer.get_topics
            # can read obj.topics.all() straight from the cache below instead of
            # each session firing its own query (Sentry's N+1 report on this endpoint).
            .prefetch_related(
                Prefetch(
                    "topics",
                    queryset=SessionTopic.objects.order_by(
                        "-is_primary", "topic_id", "subtopic_id"
                    ),
                )
            )
        )

        if session_id:
            sessions = sessions.filter(session_key=session_id)
        if date_from:
            sessions = sessions.filter(created_at__date__gte=date_from)
        if date_to:
            sessions = sessions.filter(created_at__date__lte=date_to)

        paginator = SessionPagination()
        result_page = paginator.paginate_queryset(sessions, request)
        serializer = SessionTopicsSerializer(result_page, many=True)
        return paginator.get_paginated_response(serializer.data)

class SmartEventsAPI(APIView):
    """Smart events (agent-scheduled follow-ups) for another service to consume.

    Filterable per user, optionally to one session, a status/event_type, and
    a date range on created_at -- mirrors SessionTopicsAPI's shape.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        serializer = SmartEventFilterSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        user_id = validated["user_id"]
        session_id = validated.get("session_id")
        status_filter = validated.get("status")
        event_type = validated.get("event_type")
        date_from = validated.get("date_from")
        date_to = validated.get("date_to")

        # Read from UserData (the mirror of SmartEvent), same response shape.
        events = smart_event_rows(
            user_id, session_id=session_id, status=status_filter, event_type=event_type,
            date_from=date_from, date_to=date_to,
        )

        paginator = SessionPagination()
        result_page = paginator.paginate_queryset(events, request)
        serializer = SmartEventUserDataSerializer([smart_event_view(row) for row in result_page], many=True)
        return paginator.get_paginated_response(serializer.data)

class UserEntityMemoryAPI(APIView):
    """User entity memory (the facts the agent remembers about a user) for
    another service to consume. Personal data, so it requires the service
    admin token. Returns the same cleaned view the agent reads; a user with
    no memory yet gets empty entities and updated_at null.
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        authorization = request.headers.get("Authorization", "").strip().split()
        token = (
            authorization[1]
            if len(authorization) == 2
            and authorization[0].lower() in {"bearer", "token"}
            else None
        )
        if not WS_AUTH_ADMIN_TOKEN or token != WS_AUTH_ADMIN_TOKEN:
            return Response({"detail": "Forbidden"}, status=status.HTTP_403_FORBIDDEN)

        serializer = UserEntityMemoryFilterSerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        user_id = serializer.validated_data["user_id"]

        # Read from UserData (the mirror of UserEntityMemory), same response shape.
        entities, updated_at = entity_memory_view(user_id)

        return Response({
            "user_id": user_id,
            "entities": entities,
            "updated_at": updated_at,
        })

def health_check(request):
    return render(request, "health.html", {
        "status": "ok",
        "version": os.getenv("APP_VERSION", "unknown")
    })

class UserManageAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = UserManageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        action = data["action"]

        if action == "create":
            result = create_user(data)

        elif action == "update":
            result = update_user(data)

        elif action == "delete":
            result = delete_user(data)

        else:
            return Response({"error": "invalid action"}, status=400)

        if "error" in result:
            return Response(result, status=400)

        return Response(result)

class TraitFocusStatusAPI(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        create_log(
            input_data=dict(request.query_params),
            log_type="API",
            name="TraitFocusStatusAPI GET",
        )

        try:
            serializer = TraitFocusStatusSerializer(data=request.query_params)
            serializer.is_valid(raise_exception=True)

            user = serializer.get_user(serializer.validated_data, request)

            profile, _ = UserProfile.objects.get_or_create(user=user)

            response_data = {
                "status": "success",
                "user_id": user.id,
                "primary_trait_focus_complete": profile.primary_trait_focus_complete,
                "missing_trait_focus": profile.missing_trait_focus,
            }

            return Response(response_data)

        except Exception as e:
            return Response({
                "status": "failed",
                "user_id": request.query_params.get("user_id"),
                "message": str(e),
            }, status=400)

    def post(self, request):
        create_log(
            input_data=request.data,
            log_type="API",
            name="TraitFocusStatusAPI POST",
        )

        serializer = TraitFocusStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        user = serializer.get_user(serializer.validated_data, request)
        profile, _ = UserProfile.objects.get_or_create(user=user)

        fields = [
            "primary_trait_focus_complete",
            "missing_trait_focus",
            "profile_completeness",
            "question_mix",
        ]

        updated_fields = []
        for field in fields:
            if field in serializer.validated_data:
                setattr(profile, field, serializer.validated_data[field])
                updated_fields.append(field)

        profile.save(update_fields=updated_fields)

        return Response({
            "status": "success",
            "user_id": user.id,
        })
    
class KpiResultsAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        create_log(
            input_data=request.data,
            log_type="API",
            name="KpiResultsAPI POST",
        )

        serializer = KpiResultsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        kpi_result, created = KpiResult.objects.update_or_create(
            user_id=data["user_id"],
            calculation_date=data["calculationDate"],
            defaults={
                "bilateral_brain_functioning": data["bilateralBrainFunctioning"],
                "integrative_reasoning": data["integrativeReasoning"],
                "grounded_mindset": data["groundedMindset"],
                "evolving_awareness": data["evolvingAwareness"],
                "movement_rest": data["movementRest"],
                "neuroplasticity_score": data["neuroplasticityScore"],
            },
        )

        return Response({
            "status": "success",
            "user_id": kpi_result.user_id,
            "calculationDate": str(kpi_result.calculation_date),
            "created": created,
        }, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

def session_detail(request, session_id):
    session = UserSession.objects.get(id=session_id)
    history = History.objects.filter(session=session)

    logs_tool = Log.objects.filter(
        session=session,
        log_type="tool"
    ).order_by("-created_at")

    logs_error = Log.objects.filter(
        session=session,
        log_type="error"
    ).order_by("-created_at")

    return render(request, "session_detail.html", {
        "session": session,
        "history": history,
        "logs_tool": logs_tool,
        "logs_error": logs_error,
    })

EMOTION_PROMPTS = {
    "positive": EMOTION_POSITIVE_PROMPT,
    "negative": EMOTION_NEGATIVE_PROMPT,
}
class EmotionSnapshotAPI(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        try:
            data = request.data
            user_id = data.get("user_id")
            session_id = data.get("session_id")
            source = data.get("source")
            emotion_data = data.get("emotion", {})
            sample_count = data.get("sample_count")
            captured_at = data.get("captured_at")

            if not all([session_id, emotion_data]):
                return Response(
                    {"error": "Missing required fields: session_id, emotion"},
                    status=400
                )

            # The session already belongs to a user, so take the user from it
            # rather than trusting the client's user_id (some clients send a
            # UUID from another service, which is not our User.id).
            try:
                session = UserSession.objects.select_related("user").get(session_key=session_id)
            except UserSession.DoesNotExist:
                return Response({"error": "Session not found"}, status=404)

            user = session.user
            if user_id is not None and str(user_id).isdigit() and int(user_id) != user.id:
                return Response({"error": "user_id does not match session"}, status=400)
            if user_id is not None and not str(user_id).isdigit():
                logger.warning(
                    "EmotionSnapshotAPI: ignoring non-integer user_id=%s, using session owner user_id=%s (session_id=%s)",
                    user_id, user.id, session_id,
                )
            user_id = user.id

            if not isinstance(emotion_data, dict):
                return Response({"error": "emotion must be an object"}, status=400)

            emotion_type = emotion_data.get("type")
            emotion_score = emotion_data.get("score")
            ranked = emotion_data.get("ranked", [])

            if not emotion_type or emotion_score is None:
                return Response(
                    {"error": "Missing emotion type or score"},
                    status=400
                )

            try:
                emotion_score = float(emotion_score)
            except (TypeError, ValueError):
                return Response({"error": "emotion score must be a number"}, status=400)

            emotion_class = classify_emotion(emotion_type)

            try:
                captured_at_dt = parse_datetime(captured_at) if captured_at else timezone.now()
            except (TypeError, ValueError):
                captured_at_dt = None
            if captured_at_dt is None:
                return Response({"error": "captured_at must be an ISO 8601 datetime"}, status=400)

            emotion = Emotion.objects.create(
                user=user,
                session=session,
                source=source,
                emotion_type=emotion_type,
                emotion_class=emotion_class,
                score=emotion_score,
                ranked=ranked,
                sample_count=sample_count or 1,
                captured_at=captured_at_dt
            )

            pattern_detected = detect_emotion_pattern(
                user_id,
                session_id,
                emotion_class
            )

            if pattern_detected and not has_asked_about_emotion_class(
                user_id,
                session_id,
                emotion_class
            ):

                if emotion_class == "neutral":
                    logger.info(
                        f"Emotion class is neutral for user_id={user_id}, "
                        f"session_id={session_id}. No prompt sent."
                    )
                    return Response({"status": "ok"}, status=200)

                emotion_prompt = EMOTION_PROMPTS.get(
                    emotion_class,
                )

                channel_layer = get_channel_layer()

                if channel_layer:
                    try:
                        async_to_sync(channel_layer.group_send)(
                            f"{session_id}",
                            {
                                "type": "emotion.signal",
                                "prompt": emotion_prompt,
                                "emotion_class": emotion_class,
                                "history_id": emotion.id,
                            },
                        )
                        # Record that we asked, so has_asked_about_emotion_class()
                        # blocks repeat signals for this class in this session.
                        send_emotion_prompt(user_id, session_id, emotion_class)
                    except Exception as e:
                        logger.warning(
                            f"Failed to deliver emotion signal "
                            f"(session_id={session_id}, error={e})"
                        )

            return Response(
                {
                    "status": "ok",
                    "emotion_class": emotion_class
                },
                status=200
            )

        except Exception as e:
            logger.exception(f"Error in EmotionSnapshotAPI: {str(e)}")
            return Response({"error": str(e)}, status=500)