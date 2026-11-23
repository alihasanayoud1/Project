from django.urls import path, include
from rest_framework.routers import DefaultRouter

from aiflow.classifier_bench import classifier_bench
from aiflow.grpc_api.proto_view import chat_proto
from aiflow.views import (
    index,
    history_audio,
    UserSessionAnalyzeAPI,
    SessionAnalyzeAPI,
    UploadFileView,
    SearchVectorView,
    AdminAnalysisListAPI,
    RevokeWsTokenCacheAPI,
    UserManageAPI,
    TraitFocusStatusAPI,
    AnalysesByUsersAPI,
    KpiResultsAPI,
    SessionTopicsAPI,
    SmartEventsAPI,
    EmotionSnapshotAPI,
    UserEntityMemoryAPI,
)


router = DefaultRouter()

urlpatterns = [
    path('', include(router.urls)),

    path("chat", index, name="chat"),
    path("grpc/chat.proto", chat_proto, name="chat-proto"),
    path("classifier-bench", classifier_bench, name="classifier-bench"),


    path("user/manage", UserManageAPI.as_view()),
    path("profile/trait-focus-status",TraitFocusStatusAPI.as_view(),name="trait-focus-status"),
    path("admin/history/audio/<int:pk>/<str:field>/", history_audio, name="history_audio"),
    path('user_analyze/<int:user_id>', UserSessionAnalyzeAPI.as_view(), name='user-session-analyze'),
    path('session_analyze', SessionAnalyzeAPI.as_view(), name='session-analyze'),
    path('upload_file', UploadFileView.as_view(), name='upload-file'),
    path("search", SearchVectorView.as_view(), name="search"), 
    path("get_analyze", AdminAnalysisListAPI.as_view(), name='get_analyze'),
    path("get_analyses_by_users", AnalysesByUsersAPI.as_view(), name='get_analyses_by_users'),
    path("kpi-results", KpiResultsAPI.as_view(), name="kpi-results"),
    path("session_topics", SessionTopicsAPI.as_view(), name="session-topics"),
    path("smart_events", SmartEventsAPI.as_view(), name="smart-events"),
    path("user_entity_memory", UserEntityMemoryAPI.as_view(), name="user-entity-memory"),
    path("auth/revoke-token-cache", RevokeWsTokenCacheAPI.as_view(), name="revoke-ws-token-cache"),
    path("emotion-snapshot", EmotionSnapshotAPI.as_view(), name="emotion-snapshot"),
]