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


def temperature_options(model, temperature):
    # gpt-6-luna only accepts the default temperature, so don't send one.
    if "luna" in (model or "").lower():
        return {}
    return {"temperature": temperature}


def _azure_text_options():
    # Text models (e.g. gpt-6-luna) may live on their own Azure resource.
    if os.getenv("AZURE_TEXT_ENDPOINT"):
        return {
            "azure_endpoint": os.getenv("AZURE_TEXT_ENDPOINT"),
            "api_key": os.getenv("AZURE_OPENAI_KEY"),
            "api_version": os.getenv("AZURE_TEXT_API_VERSION"),
        }
    return {
        "azure_endpoint": os.getenv("AZURE_OPENAI_ENDPOINT"),
        "api_key": os.getenv("AZURE_OPENAI_API_KEY"),
        "api_version": os.getenv("AZURE_OPENAI_API_VERSION"),
    }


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
            **temperature_options(MODEL, 0),
        )

    else:
        set_tracing_disabled(True)
        options = _azure_text_options()
        _clients["OPENAI_ASYNC_CLIENT"] = AsyncAzureOpenAI(**options)
        _clients["OPENAI_CLIENT"] = AzureOpenAI(**options)
        _clients["LANGCHAIN_CHAT"] = AzureChatOpenAI(
            **options,
            deployment_name=MODEL,
            **temperature_options(MODEL, 0),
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
