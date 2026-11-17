from unittest import TestCase

from aiflow.embedding_config import (
    get_embedding_model,
    normalize_azure_endpoint,
)


class EmbeddingConfigTest(TestCase):
    def test_azure_resource_root_is_preserved(self):
        endpoint = "https://example.cognitiveservices.azure.com/"

        self.assertEqual(normalize_azure_endpoint(endpoint), endpoint)

    def test_azure_api_path_is_normalized_to_resource_root(self):
        endpoint = (
            "https://example.cognitiveservices.azure.com/"
            "openai/v1/embeddings?api-version=2023-05-15"
        )

        self.assertEqual(
            normalize_azure_endpoint(endpoint),
            "https://example.cognitiveservices.azure.com/",
        )

    def test_embedding_model_falls_back_to_legacy_setting_in_azure_mode(self):
        self.assertEqual(
            get_embedding_model(
                True,
                {"EMBEDDING_MODEL": "text-embedding-3-small"},
            ),
            "text-embedding-3-small",
        )

    def test_embedding_deployment_takes_precedence_in_azure_mode(self):
        self.assertEqual(
            get_embedding_model(
                True,
                {
                    "AZURE_EMBEDDING_DEPLOYMENT": "embedding-deployment",
                    "EMBEDDING_MODEL": "legacy-model",
                },
            ),
            "embedding-deployment",
        )

    def test_missing_azure_endpoint_fails_with_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "AZURE_EMBEDDING_ENDPOINT"):
            normalize_azure_endpoint(None)

    def test_relative_azure_endpoint_fails_with_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "absolute HTTP"):
            normalize_azure_endpoint("/openai/v1/embeddings")
