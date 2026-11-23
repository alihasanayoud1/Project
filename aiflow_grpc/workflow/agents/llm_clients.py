# aiflow/core/llm_clients.py
import os
from types import SimpleNamespace

from agents import set_tracing_disabled
from openai import AsyncOpenAI, OpenAI

from aiflow.ai_config import (
    BEDROCK_REGION,
    OPENAI_API_KEY,
    TEXT_MODEL as MODEL,
    USE_BEDROCK,
    use_bedrock_api_key_for_boto3,
)
from aiflow.workflow.agents.base.json_llm import JSON_ONLY_INSTRUCTION, parse_json_object

_CLIENT_NAMES = {"OPENAI_ASYNC_CLIENT", "OPENAI_CLIENT", "LANGCHAIN_CHAT"}
_clients = {}

# On Bedrock every text model runs on the Converse API through LiteLLM. Chat
# calls on Bedrock's OpenAI-compatible endpoint (bedrock-mantle) hang without
# a reply, so the OpenAI SDK clients are only used with AI_PROVIDER=openai.


def openai_client_kwargs() -> dict:
    """api_key for an OpenAI SDK client (AI_PROVIDER=openai only)."""
    if USE_BEDROCK:
        raise RuntimeError("OpenAI SDK clients are not used on Bedrock; use llm_clients.OPENAI_CLIENT")
    if not OPENAI_API_KEY:
        raise RuntimeError("Set OPENAI_API_KEY when AI_PROVIDER=openai")
    return {"api_key": OPENAI_API_KEY}


def _bedrock_model_id(model) -> str:
    """LiteLLM needs the "bedrock/" prefix. It reads the region and the API key
    from the environment (without a key it falls back to the AWS credential
    chain)."""
    # Agents SDK traces go to OpenAI; keep them off on Bedrock.
    set_tracing_disabled(True)
    use_bedrock_api_key_for_boto3()
    if BEDROCK_REGION:
        os.environ.setdefault("AWS_REGION_NAME", BEDROCK_REGION)
    model = model or MODEL
    return model if model.startswith("bedrock/") else f"bedrock/{model}"


def bedrock_text_model(model=None):
    """Agents SDK model for TEXT_MODEL on Bedrock's Converse API."""
    from agents.extensions.models.litellm_model import LitellmModel

    return LitellmModel(model=_bedrock_model_id(model))


def text_agent_model(model=None):
    """Agents SDK model for TEXT_MODEL on AI_PROVIDER."""
    if USE_BEDROCK:
        return bedrock_text_model(model)
    from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel

    return OpenAIChatCompletionsModel(model=model or MODEL, openai_client=_get("OPENAI_ASYNC_CLIENT"))


def _without_json_mode(kwargs):
    """LiteLLM fakes JSON mode on Claude with a generic tool, which comes back
    as {} or wrapped in {"output": ...}. Ask for JSON in the system prompt
    instead; the reply is then cut down to the object (it arrives in a
    markdown fence). Returns whether JSON mode was asked for."""
    if kwargs.get("response_format") != {"type": "json_object"}:
        return False
    del kwargs["response_format"]
    messages = list(kwargs["messages"])
    if messages and messages[0].get("role") == "system":
        messages[0] = {**messages[0], "content": f"{messages[0]['content']}\n\n{JSON_ONLY_INSTRUCTION}"}
    else:
        messages.insert(0, {"role": "system", "content": JSON_ONLY_INSTRUCTION})
    kwargs["messages"] = messages
    return True


def _json_reply(response):
    message = response.choices[0].message
    message.content = parse_json_object(message.content or "", as_text=True)
    return response


class _BedrockCompletions:
    """The part of the OpenAI SDK client the app uses (chat.completions.create),
    served by LiteLLM on Bedrock. Responses keep the OpenAI shape."""

    def __init__(self, is_async):
        self._is_async = is_async

    def create(self, *, model=None, **kwargs):
        import litellm

        kwargs["model"] = _bedrock_model_id(model)
        json_mode = _without_json_mode(kwargs)
        if not self._is_async:
            response = litellm.completion(**kwargs)
            return _json_reply(response) if json_mode else response

        async def acreate():
            response = await litellm.acompletion(**kwargs)
            return _json_reply(response) if json_mode else response

        return acreate()


def _bedrock_langchain_chat(**kwargs):
    from langchain_litellm import ChatLiteLLM

    class BedrockChat(ChatLiteLLM):
        def bind(self, **bind_kwargs):
            # Same JSON-mode problem as _without_json_mode; the prompt asks
            # for JSON and json_llm parses it out of the reply.
            if bind_kwargs.get("response_format") == {"type": "json_object"}:
                bind_kwargs.pop("response_format")
            return super().bind(**bind_kwargs)

    return BedrockChat(model=_bedrock_model_id(kwargs.pop("model", None)), **kwargs)


def langchain_chat(**kwargs):
    """LangChain chat model for TEXT_MODEL on AI_PROVIDER."""
    kwargs.setdefault("model", MODEL)
    if USE_BEDROCK:
        return _bedrock_langchain_chat(**kwargs)
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(**openai_client_kwargs(), **kwargs)


def _build_clients():
    if USE_BEDROCK:
        _clients["OPENAI_ASYNC_CLIENT"] = SimpleNamespace(
            chat=SimpleNamespace(completions=_BedrockCompletions(is_async=True))
        )
        _clients["OPENAI_CLIENT"] = SimpleNamespace(
            chat=SimpleNamespace(completions=_BedrockCompletions(is_async=False))
        )
    else:
        kwargs = openai_client_kwargs()
        _clients["OPENAI_ASYNC_CLIENT"] = AsyncOpenAI(**kwargs)
        _clients["OPENAI_CLIENT"] = OpenAI(**kwargs)
    _clients["LANGCHAIN_CHAT"] = langchain_chat(temperature=0)


def _get(name):
    if not _clients:
        _build_clients()
    return _clients[name]


def __getattr__(name):
    """Build the OpenAI/Bedrock clients lazily on first access.

    Importing this module (e.g. via Django app loading) must not require
    OPENAI_API_KEY/BEDROCK_API_KEY to be set; only actually using a client
    should.
    """
    if name in _CLIENT_NAMES:
        return _get(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
