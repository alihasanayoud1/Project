"""The smart events and entity memory APIs answer from UserData with the
same response the source tables (SmartEvent, UserEntityMemory) used to give."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.test import APIClient

from aiflow.core.database.entitys import clean_entities
from aiflow.core.database.user_data import unflatten_entities
from aiflow.models import EventStatus, SmartEvent, UserData, UserDataType, UserEntityMemory
from aiflow.serializers import SmartEventSerializer
from aiflow.tasks.expired_event import expire_events


class UnflattenTest(TestCase):
    def test_round_trip(self):
        facts = {"identity.preferred_name": "Sara", "personal.children": [{"relation": "son"}],
                 "professional.job": "nurse"}
        self.assertEqual(unflatten_entities(facts), {
            "identity": {"preferred_name": "Sara"},
            "personal": {"children": [{"relation": "son"}]},
            "professional": {"job": "nurse"},
        })


class SmartEventsFromUserDataTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="views-user", password="x")
        self.client = APIClient()
        now = timezone.now()
        self.events = [
            SmartEvent.objects.create(
                user=self.user, event_type="EVENT", status=EventStatus.PENDING, priority=3,
                payload={"raw": "dentist"}, execute_at=now + timedelta(days=1),
                metadata={"user_response": "yes", "notified": True}, retry_count=2, last_error="timeout",
            ),
            SmartEvent.objects.create(
                user=self.user, event_type="REMINDER", status=EventStatus.COMPLETED,
                payload={"raw": "gym"}, execute_at=now - timedelta(days=1),
            ),
        ]

    def _get(self, **params):
        response = self.client.get(reverse("smart-events"), {"user_id": self.user.pk, **params})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_same_items_as_the_table(self):
        expected = SmartEventSerializer(
            SmartEvent.objects.filter(user=self.user).select_related("session").order_by("-created_at"),
            many=True,
        ).data
        body = self._get()
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["results"], [dict(item) for item in expected])

    def test_filters(self):
        self.assertEqual([e["event_type"] for e in self._get(status=EventStatus.COMPLETED)["results"]], ["REMINDER"])
        self.assertEqual([e["event_type"] for e in self._get(event_type="EVENT")["results"]], ["EVENT"])
        today = timezone.now().date()
        self.assertEqual(self._get(date_from=today.isoformat())["count"], 2)
        self.assertEqual(self._get(date_to=(today - timedelta(days=1)).isoformat())["count"], 0)

    def test_deleted_event_is_gone(self):
        # The archive runs on commit, which TestCase never reaches by itself.
        with self.captureOnCommitCallbacks(execute=True):
            self.events[1].delete()
        self.assertEqual([e["event_type"] for e in self._get()["results"]], ["EVENT"])

    def test_bulk_expiry_reaches_the_api(self):
        self.events[0].execute_at = timezone.now() - timedelta(hours=1)
        self.events[0].save()
        expire_events()
        row = UserData.objects.get(data_type=UserDataType.SMART_EVENT, key=str(self.events[0].pk))
        self.assertEqual(row.value["status"], EventStatus.EXPIRED)
        self.assertEqual(self._get(event_type="EVENT")["results"][0]["status"], EventStatus.EXPIRED)


@patch("aiflow.views.AUTH_ADMIN_TOKEN", "secret")  # gRPC name
class EntityMemoryFromUserDataTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="views-entities", password="x")
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION="Bearer secret")

    def _get(self):
        response = self.client.get(reverse("user-entity-memory"), {"user_id": self.user.pk})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_no_memory_yet(self):
        body = self._get()
        self.assertEqual(body["entities"], {})
        self.assertIsNone(body["updated_at"])

    def test_same_entities_as_the_table(self):
        memory = UserEntityMemory.objects.create(user=self.user, entities={
            "identity": {"preferred_name": "Sara", "birth_year": 1990},
            "professional": {"job": "nurse", "skills": ["triage", "care"]},
        })
        body = self._get()
        self.assertEqual(body["entities"], clean_entities(memory.entities))
        self.assertEqual(parse_datetime(body["updated_at"]), memory.updated_at)
        # Saved again with no fact changed: updated_at still follows the memory.
        memory.save()
        memory.refresh_from_db()
        self.assertEqual(parse_datetime(self._get()["updated_at"]), memory.updated_at)

    def test_removed_fact_is_gone(self):
        memory = UserEntityMemory.objects.create(user=self.user, entities={
            "professional": {"job": "nurse", "company": "City Hospital"},
        })
        memory.entities = {"professional": {"job": "nurse"}}
        memory.save()
        body = self._get()
        self.assertEqual(body["entities"], {"professional": {"job": "nurse"}})
        self.assertEqual(body["entities"], clean_entities(memory.entities))


class SmartEventSessionTest(TestCase):
    """session_id is the session the event was made in, even after a later
    session changed it (UserData.session follows the last change)."""

    def test_session_of_the_event_not_of_the_last_change(self):
        from aiflow.core.database.user_data import user_data_change
        from aiflow.models import UserDataActor, UserSession

        user = User.objects.create_user(username="views-session", password="x")
        first = UserSession.objects.create(user=user, session_key="session_first")
        later = UserSession.objects.create(user=user, session_key="session_later")
        event = SmartEvent.objects.create(user=user, event_type="EVENT", session=first, payload={"raw": "x"})
        with user_data_change(changed_by=UserDataActor.SYSTEM, session=later):
            event.status = EventStatus.COMPLETED
            event.save()
        client = APIClient()
        body = client.get(reverse("smart-events"), {"user_id": user.pk}).json()
        self.assertEqual(body["results"][0]["session_id"], "session_first")
        body = client.get(reverse("smart-events"), {"user_id": user.pk, "session_id": "session_first"}).json()
        self.assertEqual(body["count"], 1)
        body = client.get(reverse("smart-events"), {"user_id": user.pk, "session_id": "session_later"}).json()
        self.assertEqual(body["count"], 0)
