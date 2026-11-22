import os
from urllib.parse import urlsplit


def get_embedding_model(use_azure, environ=None):
    environ = os.environ if environ is None else environ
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
