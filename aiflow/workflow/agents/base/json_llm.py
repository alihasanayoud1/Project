"""JSON-mode LLM invoke with logged failures. No Django."""

import json


async def ainvoke_json_object(llm, prompt, *, user_id, logger):
    """Ask the LLM for a JSON object. On any failure, log and return ({}, None)."""
    try:
        bind = getattr(llm, "bind", None)
        if callable(bind):
            llm = bind(response_format={"type": "json_object"})
        response = await llm.ainvoke(prompt)
        return json.loads(response.content), response
    except Exception:
        logger.exception("Fact extraction failed for user %s", user_id)
        return {}, None
