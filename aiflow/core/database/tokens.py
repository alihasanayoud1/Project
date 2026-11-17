import logging

from asgiref.sync import sync_to_async

from aiflow.models import TokenUsage

logger = logging.getLogger(__name__)


def _extract_int(value, default=0):
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def save_token_usage(
    stage: str,
    model_name: str,
    input_tokens: int,
    output_tokens: int
):

    token_usage = TokenUsage.objects.create(
        stage=stage,
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens
    )

    return token_usage


async def save_token_usage_async(
    stage: str,
    model_name: str,
    input_tokens: int,
    output_tokens: int
):
    await sync_to_async(save_token_usage)(
        stage=stage,
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def extract_usage_tokens(response):
    if isinstance(response, dict):
        usage = response.get("usage") or {}
        if isinstance(usage, dict):
            return (
                _extract_int(usage.get("input_tokens") or usage.get("prompt_tokens")),
                _extract_int(usage.get("output_tokens") or usage.get("completion_tokens")),
            )

        usage_metadata = response.get("usage_metadata") or {}
        if isinstance(usage_metadata, dict):
            return (
                _extract_int(usage_metadata.get("input_tokens") or usage_metadata.get("prompt_tokens")),
                _extract_int(usage_metadata.get("output_tokens") or usage_metadata.get("completion_tokens")),
            )

        response_metadata = response.get("response_metadata") or {}
        if isinstance(response_metadata, dict):
            token_usage = response_metadata.get("token_usage") or response_metadata.get("usage") or {}
            if isinstance(token_usage, dict):
                return (
                    _extract_int(token_usage.get("input_tokens") or token_usage.get("prompt_tokens")),
                    _extract_int(token_usage.get("output_tokens") or token_usage.get("completion_tokens")),
                )

        return 0, 0

    usage = getattr(response, "usage", None)
    if usage is not None:
        if isinstance(usage, dict):
            return (
                _extract_int(usage.get("input_tokens") or usage.get("prompt_tokens")),
                _extract_int(usage.get("output_tokens") or usage.get("completion_tokens")),
            )

        return (
            _extract_int(getattr(usage, "prompt_tokens", None)),
            _extract_int(getattr(usage, "completion_tokens", None)),
        )

    usage_metadata = getattr(response, "usage_metadata", None)
    if usage_metadata is not None:
        if isinstance(usage_metadata, dict):
            return (
                _extract_int(usage_metadata.get("input_tokens") or usage_metadata.get("prompt_tokens")),
                _extract_int(usage_metadata.get("output_tokens") or usage_metadata.get("completion_tokens")),
            )

        return (
            _extract_int(getattr(usage_metadata, "input_tokens", None)),
            _extract_int(getattr(usage_metadata, "output_tokens", None)),
        )

    response_metadata = getattr(response, "response_metadata", None) or {}
    if isinstance(response_metadata, dict):
        token_usage = response_metadata.get("token_usage") or response_metadata.get("usage") or {}
        if isinstance(token_usage, dict):
            return (
                _extract_int(token_usage.get("input_tokens") or token_usage.get("prompt_tokens")),
                _extract_int(token_usage.get("output_tokens") or token_usage.get("completion_tokens")),
            )

        return (
            _extract_int(getattr(token_usage, "input_tokens", None)),
            _extract_int(getattr(token_usage, "output_tokens", None)),
        )

    return 0, 0


def save_response_token_usage(stage: str, model_name: str, response):
    input_tokens, output_tokens = extract_usage_tokens(response)
    try:
        save_token_usage(
            stage=stage,
            model_name=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    except Exception as e:
        logger.warning(f"Failed to save token usage: {e}")


async def save_response_token_usage_async(stage: str, model_name: str, response):
    input_tokens, output_tokens = extract_usage_tokens(response)
    try:
        await save_token_usage_async(
            stage=stage,
            model_name=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    except Exception as e:
        logger.warning(f"Failed to save token usage: {e}")