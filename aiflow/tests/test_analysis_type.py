from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from aiflow.core.external.profiling import _serialize_analysis
from aiflow.models import Analysis, AnalysisSource
from aiflow.serializers import AnalysisByUserSerializer, AnalysisSerializer, analysis_type


class AnalysisTypeTest(TestCase):
    """Every endpoint that returns Analysis rows says which run made them:
    analysisType = "daily" (nightly batch) or "session_close" (one session,
    when it closed)."""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user("analysis_type_user", "at@example.com", "pw")
        self.daily = Analysis.objects.create(
            user=self.user, name="Mindset Score", source=AnalysisSource.DAILY, response={}, response2="{}",
        )
        self.session_close = Analysis.objects.create(
            user=self.user, name="Mindset Score", source=AnalysisSource.SESSION, response={}, response2="{}",
        )

    def _types_by_id(self, items):
        return {item["id"]: item["analysisType"] for item in items}

    def test_source_maps_to_analysis_type(self):
        self.assertEqual(analysis_type(AnalysisSource.DAILY), "daily")
        self.assertEqual(analysis_type(AnalysisSource.SESSION), "session_close")
        self.assertIsNone(analysis_type("something_else"))

    def test_analysis_serializer_has_analysis_type(self):
        data = AnalysisSerializer([self.daily, self.session_close], many=True).data
        self.assertEqual(
            self._types_by_id(data),
            {self.daily.id: "daily", self.session_close.id: "session_close"},
        )

    def test_get_analyze_endpoint_returns_analysis_type(self):
        response = self.client.post(reverse("get_analyze"), {"user_id": self.user.id}, format="json")
        self.assertEqual(response.status_code, 200)
        items = response.json()["users"][0]["analyses"]["MINDSET"]
        self.assertEqual(
            self._types_by_id(items),
            {self.daily.id: "daily", self.session_close.id: "session_close"},
        )
        self.assertIn("analysisType", response.json()["_meta"]["types"])

    def test_get_analyses_by_users_endpoint_returns_analysis_type(self):
        response = self.client.post(
            reverse("get_analyses_by_users"), {"user_ids": [self.user.id]}, format="json",
        )
        self.assertEqual(response.status_code, 200)
        items = response.json()["users"][0]["analyses"]["MINDSET"]
        self.assertEqual(
            self._types_by_id(items),
            {self.daily.id: "daily", self.session_close.id: "session_close"},
        )
        self.assertIn("analysisType", response.json()["_meta"]["types"])

    def test_profiling_payload_has_analysis_type(self):
        self.assertEqual(_serialize_analysis(self.daily)["analysisType"], "daily")
        self.assertEqual(_serialize_analysis(self.session_close)["analysisType"], "session_close")

    def test_by_user_serializer_field_list_includes_source(self):
        self.assertIn("source", AnalysisByUserSerializer.Meta.fields)
