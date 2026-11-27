import json
import logging
import os
from openai import OpenAI, AzureOpenAI, OpenAIError

from aiflow.taxonomy import get_taxonomy, render_taxonomy
from aiflow.workflow.prompts.base.analyze_prompt import prompt
from aiflow.workflow.agents.llm_clients import temperature_options
USE_AZUR = os.getenv("USE_AZURE", "false").lower() == "true"
MODEL = os.getenv("MODEL")

logger = logging.getLogger(__name__)

class Analyze:
    def __init__(self, api_key=None, model=MODEL):
        if not USE_AZUR: 
            self.client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
        else:
            self.client = AzureOpenAI(
                api_key=os.getenv("AZURE_OPENAI_API_KEY"),
                azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
                api_version=os.getenv("AZURE_OPENAI_API_VERSION")
            )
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
                **temperature_options(self.model, 0),
            )

            return json.loads(response.choices[0].message.content)

        except (OpenAIError, json.JSONDecodeError, ValueError, KeyError, IndexError) as e:
            logger.warning("Analyze failed: %s", e)
            return None
