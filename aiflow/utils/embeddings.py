import asyncio
import json
import logging
import os
import time

from openai import AsyncAzureOpenAI, AsyncOpenAI, AzureOpenAI, OpenAI

from aiflow.embedding_config import (
    EMBEDDING_DIMENSIONS,
    get_embedding_model,
    normalize_azure_endpoint,
)

logger = logging.getLogger(__name__)

USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"
# Separate from USE_BEDROCK: vectors from different models cannot be compared,
# so switching means re-embedding the stored rows (see backfill_history_embeddings).
USE_BEDROCK = os.getenv("USE_BEDROCK", "false").lower() == "true"
MODEL = get_embedding_model(USE_AZURE, use_bedrock=USE_BEDROCK)
DEFAULT_EMBEDDING_RETRIES = 3

# Cohere Embed input_type (Bedrock only): stored rows are embedded as
# documents, search text as a query. Ignored by OpenAI / Azure.
DOCUMENT = "search_document"
QUERY = "search_query"

_client = None
_async_client = None
_bedrock_client = None


def _get_bedrock_client():
    global _bedrock_client
    if _bedrock_client is not None:
        return _bedrock_client

    if "cohere.embed" not in (MODEL or ""):
        raise RuntimeError(
            f"EMBEDDING_MODEL={MODEL!r} is not supported: use a Cohere Embed "
            f"model, which returns the {EMBEDDING_DIMENSIONS} dimensions the vector "
            "columns are built for"
        )
    region = os.getenv("BEDROCK_REGION") or os.getenv("AWS_REGION")
    if not region:
        raise RuntimeError("BEDROCK_REGION is required when USE_BEDROCK=true")

    # boto3 >= 1.39 authenticates with a Bedrock API key read from
    # AWS_BEARER_TOKEN_BEDROCK; without one it falls back to IAM credentials.
    api_key = os.getenv("BEDROCK_API_KEY")
    if api_key:
        os.environ.setdefault("AWS_BEARER_TOKEN_BEDROCK", api_key)

    import boto3

    _bedrock_client = boto3.client("bedrock-runtime", region_name=region)
    logger.info("Using Bedrock Embeddings | region=%s | model=%s", region, MODEL)
    return _bedrock_client


def _bedrock_embedding(text: str, input_type: str):
    response = _get_bedrock_client().invoke_model(
        modelId=MODEL,
        contentType="application/json",
        accept="application/json",
        body=json.dumps({
            "texts": [text],
            "input_type": input_type,
            "embedding_types": ["float"],
            "output_dimension": EMBEDDING_DIMENSIONS,
        }),
    )
    body = json.loads(response["body"].read())
    embeddings = body["embeddings"]
    if isinstance(embeddings, dict):
        embeddings = embeddings["float"]

    headers = response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
    usage = {"usage": {"input_tokens": headers.get("x-amzn-bedrock-input-token-count", 0)}}
    return embeddings[0], usage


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
    if isinstance(response, dict):  # Bedrock: {"usage": {"input_tokens": n}}
        logger.info(
            "[Embedding] model=%s | input_tokens=%s",
            MODEL,
            response["usage"].get("input_tokens", "N/A"),
        )
        return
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


def _embedding_from_response(response, vector=None):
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
    return vector if vector is not None else response.data[0].embedding


async def _embedding_from_response_async(response, vector=None):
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
    return vector if vector is not None else response.data[0].embedding


def get_embedding(text: str, retries: int = DEFAULT_EMBEDDING_RETRIES, input_type: str = DOCUMENT):
    text = _normalize_text(text)
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            if USE_BEDROCK:
                vector, usage = _bedrock_embedding(text, input_type)
                return _embedding_from_response(usage, vector)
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


async def get_embedding_async(text: str, retries: int = DEFAULT_EMBEDDING_RETRIES, input_type: str = DOCUMENT):
    text = _normalize_text(text)
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            if USE_BEDROCK:
                # boto3 is blocking; keep it off the event loop.
                vector, usage = await asyncio.to_thread(_bedrock_embedding, text, input_type)
                return await _embedding_from_response_async(usage, vector)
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
