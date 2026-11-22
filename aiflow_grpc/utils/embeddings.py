import asyncio
import logging
import os
import time

from openai import AsyncAzureOpenAI, AsyncOpenAI, AzureOpenAI, OpenAI

from aiflow.embedding_config import (
    get_embedding_model,
    normalize_azure_endpoint,
)

logger = logging.getLogger(__name__)

USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"
MODEL = get_embedding_model(USE_AZURE)
DEFAULT_EMBEDDING_RETRIES = 3

_client = None
_async_client = None


def _azure_endpoint():
    raw_endpoint = os.getenv("AZURE_EMBEDDING_ENDPOINT")
    endpoint = normalize_azure_endpoint(raw_endpoint)
    if raw_endpoint and raw_endpoint.rstrip("/") != endpoint.rstrip("/"):
        logger.warning(
            "Ignoring path in AZURE_EMBEDDING_ENDPOINT; "
            "using Azure resource root %s",
            endpoint,
        )
    return endpoint


def _get_client():
    global _client
    if _client is not None:
        return _client

    if USE_AZURE:
        if not MODEL:
            raise RuntimeError(
                "AZURE_EMBEDDING_DEPLOYMENT or EMBEDDING_MODEL is required "
                "when USE_AZURE=true"
            )
        endpoint = _azure_endpoint()
        _client = AzureOpenAI(
            api_key=os.getenv("AZURE_EMBEDDING_KEY"),
            azure_endpoint=endpoint,
            api_version=os.getenv("AZURE_API_VERSION", "2024-02-01"),
        )
        logger.info(
            "Using Azure OpenAI Embeddings | endpoint=%s | deployment=%s",
            endpoint,
            MODEL,
        )
    else:
        _client = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
        )
        logger.info(
            "Using OpenAI Embeddings | model=%s",
            MODEL,
        )

    return _client


def _get_async_client():
    global _async_client
    if _async_client is not None:
        return _async_client

    if USE_AZURE:
        if not MODEL:
            raise RuntimeError(
                "AZURE_EMBEDDING_DEPLOYMENT or EMBEDDING_MODEL is required "
                "when USE_AZURE=true"
            )
        endpoint = _azure_endpoint()
        _async_client = AsyncAzureOpenAI(
            api_key=os.getenv("AZURE_EMBEDDING_KEY"),
            azure_endpoint=endpoint,
            api_version=os.getenv("AZURE_API_VERSION", "2024-02-01"),
        )
    else:
        _async_client = AsyncOpenAI(
            api_key=os.getenv("OPENAI_API_KEY"),
        )
    return _async_client


def _normalize_text(text: str) -> str:
    return text.strip().replace("\n", " ")


def _log_embedding_usage(response):
    usage = getattr(response, "usage", None)
    if usage:
        logger.info(
            "[Embedding] model=%s | prompt_tokens=%s | total_tokens=%s",
            MODEL,
            getattr(usage, "prompt_tokens", "N/A"),
            getattr(usage, "total_tokens", "N/A"),
        )
    else:
        logger.info(
            "[Embedding] model=%s | usage information not available",
            MODEL,
        )


def _embedding_from_response(response):
    _log_embedding_usage(response)
    try:
        from aiflow.core.database.tokens import save_response_token_usage
        save_response_token_usage(
            stage="Embedding question",
            model_name=MODEL or "",
            response=response,
        )
    except Exception as e:
        logger.warning("Failed to save token usage: %s", e)
    return response.data[0].embedding


async def _embedding_from_response_async(response):
    # The ORM can't be called directly from an async context, so the token
    # usage write goes through the sync_to_async wrapper.
    _log_embedding_usage(response)
    try:
        from aiflow.core.database.tokens import save_response_token_usage_async
        await save_response_token_usage_async(
            stage="Embedding question",
            model_name=MODEL or "",
            response=response,
        )
    except Exception as e:
        logger.warning("Failed to save token usage: %s", e)
    return response.data[0].embedding


def get_embedding(text: str, retries: int = DEFAULT_EMBEDDING_RETRIES):
    text = _normalize_text(text)
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            response = _get_client().embeddings.create(
                model=MODEL,
                input=text,
            )
            return _embedding_from_response(response)
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Embedding attempt %s/%s failed: %s",
                attempt,
                retries,
                exc,
            )
            if attempt < retries:
                time.sleep(0.25 * attempt)
    logger.error("Embedding failed after %s attempts: %s", retries, last_error)
    return None


async def get_embedding_async(text: str, retries: int = DEFAULT_EMBEDDING_RETRIES):
    text = _normalize_text(text)
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            response = await _get_async_client().embeddings.create(
                model=MODEL,
                input=text,
            )
            return await _embedding_from_response_async(response)
        except Exception as exc:
            last_error = exc
            logger.warning(
                "Embedding attempt %s/%s failed: %s",
                attempt,
                retries,
                exc,
            )
            if attempt < retries:
                await asyncio.sleep(0.25 * attempt)
    logger.error("Embedding failed after %s attempts: %s", retries, last_error)
    return None
