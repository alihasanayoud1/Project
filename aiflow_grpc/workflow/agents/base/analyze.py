import json
import logging
from openai import OpenAIError

from aiflow.ai_config import TEXT_MODEL
from aiflow.taxonomy import get_taxonomy, render_taxonomy
from aiflow.workflow.prompts.base.analyze_prompt import prompt
MODEL = TEXT_MODEL

logger = logging.getLogger(__name__)

class Analyze:
    def __init__(self, api_key=None, model=MODEL):
        from aiflow.workflow.agents.llm_clients import OPENAI_CLIENT
        self.client = OPENAI_CLIENT
        self.model = model

    def analyze_history(self, conversation_text: str) -> dict | None:
        """Return the raw category payload from the model, or None if it failed.

        The payload is not trusted here: aiflow.taxonomy.rules validates it.
        """
        if not conversation_text.strip():
            return None

        try:
            taxonomy_block = render_taxonomy(get_taxonomy())
            agent_prompt = prompt.format(
                taxonomy_block=taxonomy_block,
                conversation_text=conversation_text,
            )
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": agent_prompt},
                    {"role": "user", "content": conversation_text}
                ],
                response_format={"type": "json_object"},
                temperature=0,
            )

            return json.loads(response.choices[0].message.content)

        except (OpenAIError, json.JSONDecodeError, ValueError, KeyError, IndexError) as e:
            logger.warning("Analyze failed: %s", e)
            return None
