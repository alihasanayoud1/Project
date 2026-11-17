import os
from urllib.parse import urlsplit


# Must match the VectorField(dimensions=...) columns in models.py.
EMBEDDING_DIMENSIONS = 1536
# Cohere Embed v4 is the Bedrock text model that can return 1536 dimensions,
# so the existing vector columns are kept (Titan V2 stops at 1024).
DEFAULT_EMBEDDING_MODEL = "cohere.embed-v4:0"


def get_embedding_model(use_azure, environ=None, use_bedrock=False):
    environ = os.environ if environ is None else environ
    if use_bedrock:
        return environ.get("EMBEDDING_MODEL") or DEFAULT_EMBEDDING_MODEL
    if use_azure:
        return environ.get("AZURE_EMBEDDING_DEPLOYMENT") or environ.get(
            "EMBEDDING_MODEL"
        )
    return environ.get("EMBEDDING_MODEL")


def normalize_azure_endpoint(endpoint):
    if not endpoint:
        raise RuntimeError("AZURE_EMBEDDING_ENDPOINT is required when USE_AZURE=true")

    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError("AZURE_EMBEDDING_ENDPOINT must be an absolute HTTP(S) URL")

    return f"{parsed.scheme}://{parsed.netloc}/"
