import openai
import os
import re
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.summary_format import compact_session_summary
from aiflow.workflow.prompts.base.summary_prompt import BASE_PROMPT

import logging
logger = logging.getLogger(__name__)

MODEL = os.getenv("MODEL")
class Summary:
    def __init__(self, model=MODEL):
        from aiflow.workflow.agents.llm_clients import OPENAI_CLIENT
        self.client = OPENAI_CLIENT
        self.model = model

    def create_summary(self, conversation_text: str, memory: str = "") -> str:
        if not conversation_text.strip():
            return None

        try:
            prompt = BASE_PROMPT
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": conversation_text}
                ]
            )

            save_response_token_usage(
                stage="summary",
                model_name=self.model or MODEL or "",
                response=response,
            )

            raw_summary = response.choices[0].message.content.strip()
            match = re.search(r"<summary>(.*?)</summary>", raw_summary, re.DOTALL | re.IGNORECASE)
            inner = match.group(1).strip() if match else raw_summary
            return compact_session_summary(inner)

        except Exception as e:
            logger.warning(f"[scoring_answer] Error: {e}")
            return None