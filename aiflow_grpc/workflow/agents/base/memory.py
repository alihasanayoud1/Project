import json
import copy
import logging

from langchain_classic.prompts import PromptTemplate

from aiflow.ai_config import TEXT_MODEL
from aiflow.core.database import (
    get_user_entities,
    save_user_entities,
)
from aiflow.core.database.tokens import save_response_token_usage_async
from aiflow.workflow.agents.base.json_llm import ainvoke_json_object

logger = logging.getLogger(__name__)

MODEL = TEXT_MODEL


class EntityMemory:

    def __init__(self, user):
        from aiflow.workflow.prompts.base.memory_prompt import BASE_PROMPT
        from aiflow.workflow.agents.llm_clients import LANGCHAIN_CHAT
        self.user = user
        self.llm = LANGCHAIN_CHAT
        self.entities = {}
        self.prompt = PromptTemplate(
            input_variables=["input", "entities"],
            template=BASE_PROMPT
        )
        

    async def save_entities(self, new_entities):
        
        merged = await save_user_entities(self.user, self.entities, new_entities)
        self.entities = copy.deepcopy(merged)
        return merged

    async def extract_entities(self, text):
        self.entities = await get_user_entities(self.user)

        prompt = self.prompt.format(
            input=text,
            entities=json.dumps(self.entities)
        )
        parsed, response = await ainvoke_json_object(
            self.llm, prompt, user_id=self.user, logger=logger
        )
        if response is not None:
            try:
                await save_response_token_usage_async(
                    stage="memory",
                    model_name=MODEL or getattr(self.llm, "model_name", ""),
                    response=response,
                )
            except Exception:
                logger.warning(
                    "Failed to save token usage for fact extraction user %s",
                    self.user,
                )
        return parsed

    async def predict(self, input_text):
        new_entities = await self.extract_entities(input_text)
        if new_entities:
            logger.info("----  New Entities -----")
            logger.info(new_entities)
            await self.save_entities(new_entities)

        return new_entities