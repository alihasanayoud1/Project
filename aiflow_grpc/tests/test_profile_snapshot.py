"""Profile snapshot (profiling service + backend) and what KAION uses from it:
normalising, Scenario D/E readiness, opening layers L2-L4, synthesis lines."""

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.test import SimpleTestCase

from aiflow.core.database.enneagram import _from_snapshot, is_settled
from aiflow.core.external import profile_snapshot as ps
from aiflow.core.managers import measured_profile as mp
from aiflow.core.managers.continuity import Candidate
from aiflow.core.managers.session_context import (
    LAYER_FALLBACK,
    _layer_fallback,
    _profile_topic_opening,
)
from aiflow.tests.profile_fixture_302 import BODIES
from aiflow.workflow.prompts.enneagram_hypotheses import render_enneagram_hypotheses
from aiflow.workflow.prompts.measured_profile import render_insight_guidance, render_measured_profile

NOW = datetime(2026, 11, 18, 21, 0, tzinfo=dt_timezone.utc)


def snapshot(**overrides):
    return ps.normalize({**BODIES, **overrides}, {"context": "ok"}, now=NOW, user_id=302)


class NormalizeTests(SimpleTestCase):
    def test_only_answered_low_or_high_facets(self):
        names = {f["name"]: f["level"] for f in snapshot()["facets"]}
        self.assertEqual(names["PERFECTIONISM"], "HIGH")
        self.assertEqual(names["PATIENCE"], "LOW")
        self.assertNotIn("FAIRNESS", names)        # in missedTraits: not answered
        self.assertNotIn("DILIGENCE", names)       # medium

    def test_tied_mbti_pair_is_unclear(self):
        mbti = snapshot()["mbti"]
        self.assertIn("Extraversion/Introversion", mbti["unclear"])
        self.assertIn("Judging", [item["pole"] for item in mbti["clear"]])

    def test_agent_split_inside_neutral_band_is_no_signal(self):
        agent = snapshot()["agent"]
        self.assertIsNone(agent["mindset"]["side"])
        self.assertTrue(agent["brain_dominance"]["agreement"]["agrees"])

    def test_health_needs_consent_and_ready_baseline(self):
        self.assertIsNone(snapshot()["health"])
        health = snapshot(health={
            "healthConsent": True, "lastSuccessfulSyncAt": "2026-11-18T08:00:00Z",
            "latestMetrics": {"steps": 2100, "sleep": 300},
            "deviationFromBaseline": {"steps": -0.45, "sleep": -30},
            "readiness": {"movement": {"ready": True}, "sleep": {"ready": False}},
        })["health"]
        self.assertEqual(list(health["metrics"]), ["steps"])
        self.assertEqual(health["metrics"]["steps"]["deviation_pct"], -45.0)

    def test_behaviour_needs_a_sample(self):
        kept = snapshot(behavior={"daysActive": {"value": 6, "sampleSize": 14},
                                  "gameRateMean": {"value": 2, "sampleSize": 1}})["behavior"]
        self.assertEqual(list(kept), ["daysActive"])

    def test_trend_reports_moving_into_mixed(self):
        trends = snapshot()["trends"]
        self.assertEqual([t["key"] for t in trends], ["MINDSET"])
        self.assertEqual(trends[0]["to"]["side"], "mixed")

    def test_enneagram_test_and_conversation(self):
        enneagram = snapshot()["enneagram"]
        self.assertEqual(enneagram["test"]["confidence"], 0.09)
        self.assertEqual(enneagram["conversation"]["top"][0]["subtype"], "SP6")

    def test_endpoint_specs_cover_all_nine(self):
        with mock.patch.dict("os.environ", {"PROFILING_BASE_URL": "https://p.example"}), \
                mock.patch.object(ps, "_backend", return_value=("https://b.example", "token")):
            specs = ps.endpoint_specs(302)
        self.assertEqual(len(specs), 9)
        self.assertEqual(specs["context"][1]["x-session-id"], "*")
        self.assertEqual(specs["health"][1]["X-Internal-Token"], "token")

    def test_backend_skipped_without_token(self):
        with mock.patch.dict("os.environ", {"PROFILING_BASE_URL": "https://p.example"}), \
                mock.patch.object(ps, "_backend", return_value=("https://b.example", None)):
            self.assertNotIn("health", ps.endpoint_specs(302))

    def test_fetch_raw_keeps_failures_out_of_bodies(self):
        class Response:
            def __init__(self, status, body):
                self.status_code, self._body = status, body

            def json(self):
                return self._body

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, url, headers=None, params=None):
                if url.endswith("/mbti/results"):
                    return Response(500, None)
                return Response(200, {"events": []} if "activity" in url else {})

        with mock.patch.dict("os.environ", {"PROFILING_BASE_URL": "https://p.example"}), \
                mock.patch.object(ps, "_backend", return_value=("https://b.example", "t")), \
                mock.patch.object(ps.httpx, "Client", Client):
            bodies, statuses = ps.fetch_raw(302)
        self.assertEqual(statuses["mbti"], "http_500")
        self.assertNotIn("mbti", bodies)
        self.assertEqual(statuses["activity"], "ok")


class EnneagramTests(SimpleTestCase):
    def test_conclusive_needs_type_confidence(self):
        self.assertFalse(is_settled({"conclusive": True, "typeConfidence": 0}))
        self.assertTrue(is_settled({"conclusive": True, "typeConfidence": 72}))
        self.assertTrue(is_settled({"conclusive": True}))

    def test_snapshot_fallback_prefers_conversation(self):
        data = _from_snapshot(snapshot(), 2)
        self.assertEqual(data["source"], "profiling_conversation")
        self.assertFalse(data["conclusive"])

    def test_render_shows_aspects_once_per_core_type(self):
        text = render_enneagram_hypotheses(_from_snapshot(snapshot(), 2))
        self.assertEqual(text.count("blind spot:"), 1)


class InsightTests(SimpleTestCase):
    def test_ready_with_extreme_facet_and_enneagram(self):
        context = {"enneagram": _from_snapshot(snapshot(), 2), "offer_initial_synthesis": True}
        mp.apply_profile(context, snapshot())
        self.assertTrue(context["insight"]["ready"])
        self.assertTrue(context["offer_initial_synthesis"])
        self.assertIn("INSIGHT-READY", render_insight_guidance(context["insight"]))

    def test_not_ready_without_enneagram_blocks_the_offer(self):
        context = {"enneagram": None, "offer_initial_synthesis": True}
        mp.apply_profile(context, snapshot())
        self.assertFalse(context["insight"]["ready"])
        self.assertFalse(context["offer_initial_synthesis"])
        self.assertIn("NOT ENOUGH YET", render_insight_guidance(context["insight"]))

    def test_no_snapshot_keeps_previous_behaviour(self):
        context = {"enneagram": None, "offer_initial_synthesis": True}
        mp.apply_profile(context, None)
        self.assertIsNone(context["insight"])
        self.assertTrue(context["offer_initial_synthesis"])
        self.assertEqual(render_insight_guidance(None), "")

    def test_measured_profile_has_no_test_names_or_scores(self):
        text = render_measured_profile(mp.measured_profile(snapshot()))
        self.assertIn("is thorough and cares about every detail", text)
        for word in ("HEXACO", "MBTI", "PERFECTIONISM", "3.25"):
            self.assertNotIn(word, text)

    def test_gap_topics_start_with_the_focus_trait(self):
        topics = mp.gap_topics(snapshot())
        self.assertEqual(topics[0]["trait"], "MBTI:EXTRAVERSION")


class OpeningLayerTests(SimpleTestCase):
    def activity(self, hours_ago=10):
        return Candidate(key="activity:x", kind="activity", text="played a game", status="confirmed",
                         salience=0.5, created_at=NOW - timedelta(hours=hours_ago), source="app_activity")

    def test_activity_and_body_candidates(self):
        snap = snapshot(
            activity={"events": [
                {"eventType": "GAME_PLAYED", "metadata": {"gameName": "Memory Match"}, "createdAt": "2026-11-18T09:00:00Z"},
                {"eventType": "GAME_PLAYED", "metadata": {"gameName": "Memory Match"}, "createdAt": "2026-11-17T18:00:00Z"},
                {"eventType": "GAME_PLAYED", "metadata": {"gameName": "Old"}, "createdAt": "2026-11-01T10:00:00Z"},
            ]},
            health={"healthConsent": True, "deviationFromBaseline": {"sleep": -0.3},
                    "readiness": {"sleep": {"ready": True}}},
        )
        activity = mp.activity_candidates(snap, "2026-11-17T12:00:00Z", NOW)
        self.assertEqual(len(activity), 1)
        self.assertIn("Memory Match (2 times)", activity[0].text)
        body = mp.body_candidates(snap, NOW)
        self.assertIn("well below", body[0].text)
        self.assertNotIn("30", body[0].text)

    def test_layer_fallback_opens_with_fresh_activity(self):
        layer, candidate = _layer_fallback([self.activity()], NOW, LAYER_FALLBACK)
        self.assertEqual(layer, "L2")
        self.assertEqual(candidate.kind, "activity")

    def test_layer_fallback_skips_already_surfaced(self):
        item = self.activity()
        item.already_surfaced = True
        self.assertEqual(_layer_fallback([item], NOW, LAYER_FALLBACK), (None, None))

    def test_profile_topic_rests_after_use(self):
        recent = [{"strategy": "profile_topic", "decided_at": (NOW - timedelta(hours=5)).isoformat()}]
        self.assertIsNone(_profile_topic_opening(snapshot(), recent, NOW))
        topic = _profile_topic_opening(snapshot(), [], NOW)
        self.assertIn("recharge", topic["text"])


class ObjectiveLinesTests(SimpleTestCase):
    def test_lines(self):
        lines = mp.objective_lines(snapshot(behavior={"daysActive": {"value": 6, "sampleSize": 14}}))
        text = "\n".join(lines)
        self.assertIn("perfectionism high", text)
        self.assertIn("daysActive 6 (n=14)", text)
        self.assertIn("mindset went from positive", text)
        self.assertEqual(mp.objective_lines(None), [])
