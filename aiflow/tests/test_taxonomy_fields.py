from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase

from aiflow.core.database.topics import save_session_topics_sync
from aiflow.models import SessionTopic, UserSession
from aiflow.serializers import SessionTopicSerializer, classification_id
from aiflow.taxonomy import get_taxonomy, validate


class ClassificationIdTest(SimpleTestCase):
    def test_id_is_session_topic_and_subtopic(self):
        self.assertEqual(
            classification_id("sess-1", "personal_relationships", "intimate_relationships"),
            "sess-1|personal_relationships|intimate_relationships",
        )
        self.assertEqual(
            classification_id("sess-1", "personal_relationships", "family_relationships"),
            "sess-1|personal_relationships|family_relationships",
        )
        self.assertEqual(
            classification_id("sess-1", "personal_relationships", ""),
            "sess-1|personal_relationships|",
        )


class TaxonomyFieldApiTest(TestCase):
    def setUp(self):
        get_taxonomy.cache_clear()
        self.user = User.objects.create_user(username="taxonomy-fields", password="x")
        self.session = UserSession.objects.create(
            user=self.user,
            session_key="sess-relationships",
        )
        self.classification = validate(
            {
                "topics": [
                    {
                        "id": "personal_relationships",
                        "confidence": 0.91,
                        "primary": True,
                    }
                ],
                "subtopics": [
                    {"id": "intimate_relationships", "confidence": 0.88},
                    {"id": "family_relationships", "confidence": 0.64},
                ],
            },
            get_taxonomy(),
        )

    def _save(self):
        self.assertTrue(
            save_session_topics_sync(self.session.session_key, self.classification)
        )

    def _rows(self):
        payload = SessionTopicSerializer(
            SessionTopic.objects.filter(session=self.session),
            many=True,
            context={"session": self.session},
        ).data
        return {row["Taxonomy_SubtopicCode"]: row for row in payload}

    def test_resave_keeps_classification_ids(self):
        self._save()
        before = self._rows()
        before_pks = set(
            SessionTopic.objects.filter(session=self.session).values_list("id", flat=True)
        )

        self._save()

        after = self._rows()
        after_pks = set(
            SessionTopic.objects.filter(session=self.session).values_list("id", flat=True)
        )
        self.assertTrue(before_pks.isdisjoint(after_pks))
        self.assertEqual(
            {code: row["Taxonomy_Classification_ID"] for code, row in before.items()},
            {code: row["Taxonomy_Classification_ID"] for code, row in after.items()},
        )

    def test_session_topics_api_returns_the_sheet_names(self):
        self._save()
        response = self.client.get(
            "/aiflow/session_topics",
            {"user_id": self.user.id, "session_id": self.session.session_key},
        )
        self.assertEqual(response.status_code, 200)
        topics = response.json()["results"][0]["topics"]
        by_code = {row["Taxonomy_SubtopicCode"]: row for row in topics}

        topic = by_code[""]
        self.assertEqual(topic["Taxonomy_Topic"], "Personal Relationships")
        self.assertEqual(topic["Taxonomy_TopicCode"], "personal_relationships")
        self.assertIsNone(topic["Taxonomy_Subtopic"])
        self.assertEqual(topic["Taxonomy_TopicConfidence"], 0.91)
        self.assertEqual(topic["Taxonomy_SessionID"], "sess-relationships")
        self.assertEqual(topic["Taxonomy_UserID"], self.user.id)
        self.assertEqual(
            topic["Taxonomy_Classification_ID"],
            "sess-relationships|personal_relationships|",
        )

        intimate = by_code["intimate_relationships"]
        self.assertEqual(intimate["Taxonomy_Subtopic"], "Intimate relationships")
        self.assertEqual(intimate["Taxonomy_TopicConfidence"], 0.88)
        self.assertEqual(
            intimate["Taxonomy_Classification_ID"],
            "sess-relationships|personal_relationships|intimate_relationships",
        )
        self.assertEqual(
            by_code["family_relationships"]["Taxonomy_Classification_ID"],
            "sess-relationships|personal_relationships|family_relationships",
        )
