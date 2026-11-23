"""JSON-mode LLM invoke with logged failures. No Django."""

import json

# For models without a JSON mode (Claude on Bedrock), asked in the prompt instead.
JSON_ONLY_INSTRUCTION = "Respond with a single JSON object only: no prose, no markdown code fences."


def parse_json_object(text, *, as_text=False):
    """Parse the JSON object in a model reply, ignoring anything around it
    (Claude wraps it in a ```json fence even when told not to). as_text: return
    the object's text instead of the parsed value."""
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        text = text[start:end + 1]
    return text if as_text else json.loads(text)


async def ainvoke_json_object(llm, prompt, *, user_id, logger):
    """Ask the LLM for a JSON object. On any failure, log and return ({}, None)."""
    try:
        bind = getattr(llm, "bind", None)
        if callable(bind):
            llm = bind(response_format={"type": "json_object"})
        response = await llm.ainvoke(prompt)
        return parse_json_object(response.content), response
    except Exception:
        logger.exception("Fact extraction failed for user %s", user_id)
        return {}, None
