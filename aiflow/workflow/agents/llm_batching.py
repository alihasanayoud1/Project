import os

from openai import OpenAI, AzureOpenAI

USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"

_CLIENT_NAMES = {"OPENAI_CLIENT", "BATCH_OPENAI_CLIENT"}
_clients = {}


def _build_clients():
    if not USE_AZURE:
        client = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY")
        )
        _clients["OPENAI_CLIENT"] = client
        _clients["BATCH_OPENAI_CLIENT"] = client

    else:
        _clients["OPENAI_CLIENT"] = AzureOpenAI(
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
            api_version=os.getenv("AZURE_OPENAI_API_VERSION")
        )

        _clients["BATCH_OPENAI_CLIENT"] = AzureOpenAI(
            api_key=os.getenv("AZURE_BATCHING_KEY"),
            azure_endpoint=os.getenv("AZURE_BATCHING_ENDPOINT"),
            api_version=os.getenv("AZURE_BATCHING_VERSION")
        )


def __getattr__(name):
    """Build the OpenAI/Azure clients lazily on first access, not at import time."""
    if name in _CLIENT_NAMES:
        if not _clients:
            _build_clients()
        return _clients[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
