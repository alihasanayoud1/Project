import json
import logging
import os
from typing import List, Dict, Any

from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.agents.recommendation.longterm_goals_keys import BehavioralSignals
from aiflow.workflow.agents.recommendation.longterm_goals_prompt import BASE_PROMPT

logger = logging.getLogger(__name__)

MODEL = os.getenv("MODEL")

class InsightConsolidationAgent:
    def __init__(self, model_name: str = MODEL, temperature: float = 0.3):
        self.pydantic_model = BehavioralSignals
        self.prompt_text = BASE_PROMPT
        self.model_name = model_name
        self.temperature = temperature

        schema = self.pydantic_model.model_json_schema()

        self.response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": self.pydantic_model.__name__,
                "schema": schema,
                "strict": False
            }
        }

    def run(self, weekly_profiles: List[Dict[str, Any]]) -> Dict[str, Any]:
        messages = [
            {
                "role": "system",
                "content": self.prompt_text
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "task": "Consolidate weekly user insights into a single long-term profile",
                        "weekly_profiles": weekly_profiles
                    },
                    ensure_ascii=False
                )
            }
        ]

        from aiflow.workflow.agents.llm_clients import OPENAI_CLIENT, temperature_options
        logger.info("Sending consolidation request to LLM")
        response = OPENAI_CLIENT.chat.completions.create(
            model=self.model_name,
            **temperature_options(self.model_name, self.temperature),
            messages=messages,
            response_format=self.response_format
        )

        save_response_token_usage(
            stage="analysis",
            model_name=self.model_name or MODEL or "",
            response=response,
        )

        message = response.choices[0].message

        parsed = getattr(message, "parsed", None)
        content = message.content
        if parsed:
            try:
                result = self.pydantic_model.model_validate(parsed).model_dump()
                return result
            except Exception as e:
                logger.warning(f"Pydantic validation failed: {e}")
                return {"raw": content}

        return {"raw": content}