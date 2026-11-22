from aiflow.workflow.prompts.realtime.layer import (
    format_layer_data,
    format_omitted_layer_data,
    layer_token_counts,
    rendered_layer_token_counts,
)


def fit_prompt_to_budget(prompt_template, layer_data, max_tokens, count_tokens):
    marker = "__DATABASE_LAYERS__"
    if prompt_template.count(marker) != 1:
        raise ValueError("Prompt template must contain one database-layer marker")

    prefix, suffix = prompt_template.split(marker, 1)

    def render(layer_text):
        return f"{prefix}{layer_text}{suffix}"

    original_layer_text = format_layer_data(layer_data)
    original_prompt = render(original_layer_text)
    original_tokens = count_tokens(original_prompt)
    original_layer_tokens = count_tokens(original_layer_text)
    original_by_layer = layer_token_counts(layer_data, count_tokens)
    if original_tokens <= max_tokens:
        return original_prompt, {
            "tokens_before": original_tokens,
            "tokens_after": original_tokens,
            "layer_tokens_before": original_layer_tokens,
            "layer_tokens_after": original_layer_tokens,
            "layers_before": original_by_layer,
            "layers_after": original_by_layer,
            "truncated": False,
            "within_budget": True,
        }

    empty_layer_text = format_omitted_layer_data(layer_data)
    empty_prompt = render(empty_layer_text)
    empty_prompt_tokens = count_tokens(empty_prompt)
    if empty_prompt_tokens > max_tokens:
        raise ValueError(
            "REALTIME_PROMPT_MAX_TOKENS is below the fixed agent instructions "
            f"size ({empty_prompt_tokens} tokens required, {max_tokens} configured)"
        )

    layer_budget = count_tokens(empty_layer_text) + max_tokens - empty_prompt_tokens
    fitted_prompt = empty_prompt
    for _ in range(16):
        fitted_layer_text = format_layer_data(
            layer_data,
            max_tokens=layer_budget,
            count_tokens=count_tokens,
        )
        fitted_prompt = render(fitted_layer_text)
        fitted_tokens = count_tokens(fitted_prompt)
        if fitted_tokens <= max_tokens:
            break
        layer_budget = max(0, layer_budget - fitted_tokens + max_tokens + 8)
    else:
        fitted_layer_text = empty_layer_text
        fitted_prompt = empty_prompt
        fitted_tokens = empty_prompt_tokens

    return fitted_prompt, {
        "tokens_before": original_tokens,
        "tokens_after": fitted_tokens,
        "layer_tokens_before": original_layer_tokens,
        "layer_tokens_after": count_tokens(fitted_layer_text),
        "layers_before": original_by_layer,
        "layers_after": rendered_layer_token_counts(
            fitted_layer_text, count_tokens
        ),
        "truncated": fitted_layer_text != original_layer_text,
        "within_budget": fitted_tokens <= max_tokens,
    }
