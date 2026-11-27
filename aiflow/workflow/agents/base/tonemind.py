import json
import copy
import os
from enum import Enum
import logging
from asgiref.sync import sync_to_async
logger = logging.getLogger(__name__)
from langchain_openai import ChatOpenAI, AzureChatOpenAI
from langchain_classic.prompts import PromptTemplate
from aiflow.workflow.prompts.base.tonemind_prompt import BASE_PROMPT
import re
from aiflow.core.database import (
    get_user_profile,
    save_user_mind_state
)
from aiflow.core.database.tokens import save_response_token_usage_async
from aiflow.workflow.agents.llm_clients import temperature_options

USE_AZUR = os.getenv("USE_AZURE", "false").lower() == "true"
MODEL = os.getenv("MODEL")


class MindState(str, Enum):
    PRAGMATIC = "pragmatic"
    EMOTIONAL = "emotional"
    NATURAL = "natural"


class ToneMindAgent:

    def __init__(self, user):
        self.user = user

        if not USE_AZUR:
            self.llm = ChatOpenAI(
                api_key=os.getenv("OPENAI_API_KEY"),
                model=MODEL,
                **temperature_options(MODEL, 0),
            )
        else:
            self.llm = AzureChatOpenAI(
                api_key=os.getenv("AZURE_OPENAI_API_KEY"),
                azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
                api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
                deployment_name=MODEL,
                **temperature_options(MODEL, 0),
            )

        self.prompt = PromptTemplate(
            input_variables=["input", "history"],
            template=BASE_PROMPT
        )

    async def get_history(self):
        profile = await get_user_profile(self.user)

        if not profile:
            return []

        return profile.user_mind_history or []

    async def analyze(self, text):
        history = await self.get_history()
        prompt = self.prompt.format(
            input=text,
            history=json.dumps(history[-15:], ensure_ascii=False)
        )

        try:
            response = await self.llm.ainvoke(prompt)
            await save_response_token_usage_async(
                stage="analysis",
                model_name=MODEL or getattr(self.llm, "model_name", ""),
                response=response,
            )

            raw_summary = response.content.strip()
            match = re.search(r"<tone>(.*?)</tone>", raw_summary, re.DOTALL | re.IGNORECASE)
            final_response = match.group(1).strip() if match else raw_summary
            logger.info("MindState:", final_response)

            data = json.loads(final_response)

            state = data.get("user_mind_state", "natural")
            confidence = data.get("confidence", 0)
            evidence = data.get("evidence", [])

            if state not in [e.value for e in MindState]:
                state = MindState.NATURAL.value

            return {
                "user_mind_state": state,
                "confidence": confidence,
                "evidence": evidence
            }

        except Exception as e:
            logger.warning("MindState Error:", e)

            return {
                "user_mind_state": MindState.NATURAL.value,
                "confidence": 0,
                "evidence": []
            }

    async def predict(self, input_text):

        result = await self.analyze(input_text)

        
        history_item = {
            "message": input_text[:500],
            "state": result["user_mind_state"],
            "confidence": result["confidence"],
            "evidence": result["evidence"]
        }

        await save_user_mind_state(
            user=self.user,
            mind_state=result["user_mind_state"],
            evidence=" | ".join(result["evidence"]),
            history_item=history_item
        )

        return result