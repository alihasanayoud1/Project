# aiflow/core/llm_clients.py

import os

from agents import set_tracing_disabled
from openai import (
    AsyncOpenAI,
    AsyncAzureOpenAI,
    OpenAI,
    AzureOpenAI,
)
from langchain_openai import (
    ChatOpenAI,
    AzureChatOpenAI,
)

USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"
MODEL = os.getenv("MODEL")

_CLIENT_NAMES = {"OPENAI_ASYNC_CLIENT", "OPENAI_CLIENT", "LANGCHAIN_CHAT"}
_clients = {}


def _build_clients():
    if not USE_AZURE:
        _clients["OPENAI_ASYNC_CLIENT"] = AsyncOpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
        )

        _clients["OPENAI_CLIENT"] = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
        )

        _clients["LANGCHAIN_CHAT"] = ChatOpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
            model=MODEL,
            temperature=0,
        )

    else:
        set_tracing_disabled(True)
        _clients["OPENAI_ASYNC_CLIENT"] = AsyncAzureOpenAI(
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
            api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
        )

        _clients["OPENAI_CLIENT"] = AzureOpenAI(
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
            api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
        )

        _clients["LANGCHAIN_CHAT"] = AzureChatOpenAI(
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
            api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
            deployment_name=MODEL,
            temperature=0,
        )


def __getattr__(name):
    """Build the OpenAI/Azure clients lazily on first access.

    Importing this module (e.g. via Django app loading) must not require
    OPENAI_API_KEY/AZURE_OPENAI_API_KEY to be set; only actually using a
    client should.
    """
    if name in _CLIENT_NAMES:
        if not _clients:
            _build_clients()
        return _clients[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
