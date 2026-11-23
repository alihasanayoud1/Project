"""Top two Enneagram hypotheses with weights (Flow strategy: 1sp = 1.0, 3sp = 0.7)."""

from django.test import SimpleTestCase

from aiflow.core.database.enneagram import top_enneagram_candidates
from aiflow.workflow.prompts.enneagram_hypotheses import render_enneagram_hypotheses


class EnneagramWeightsTest(SimpleTestCase):
    RESPONSE = {"topCandidates": [
        {"subtype": "sp1", "cumulativeScore": 10.0},
        {"subtype": "sp3", "cumulativeScore": 7.2},
        {"subtype": "sx4", "cumulativeScore": 3.0},
    ]}

    def test_weights_are_relative_to_the_strongest(self):
        first, second = top_enneagram_candidates(self.RESPONSE)
        self.assertEqual((first["subtype"], first["weight"]), ("SP1", 1.0))
        self.assertEqual((second["subtype"], second["weight"]), ("SP3", 0.72))

    def test_scores_without_ranking_get_weights_too(self):
        first, second = top_enneagram_candidates({"scores": {"so2": 4.0, "sp9": 2.0, "sx5": 0}})
        self.assertEqual((first["weight"], second["weight"]), (1.0, 0.5))

    def test_weights_are_in_the_prompt(self):
        text = render_enneagram_hypotheses({"types": top_enneagram_candidates(self.RESPONSE)})
        self.assertIn("weight 1.0", text)
        self.assertIn("weight 0.7", text)
        self.assertIn("lean on", text)
