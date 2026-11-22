import openai
import os
import re
import json
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.prompts.base.scoring_prompt import BASE_PROMPT
import logging
logger = logging.getLogger(__name__)
USE_AZURE = os.getenv("USE_AZURE", "false").lower() == "true"
MODEL = os.getenv("MODEL")

def get_best_option(result: dict):
    answers = result.get("answers", [])
    if not answers:
        return None

    best_index, best_item = max(
        enumerate(answers, start=1),
        key=lambda x: x[1].get("answerValue", 0)
    )

    return str(best_index)


class Scoring:

    def __init__(self, model=MODEL):
        from aiflow.workflow.agents.llm_clients import OPENAI_CLIENT
        self.client = OPENAI_CLIENT
        self.model = model

    def score_statement(self, statement: str, answer: str) -> int:
        """Option B: rate the user's free-text answer against ONE sub-statement.

        Returns an integer 1-5 (5 = the answer strongly agrees with / supports
        the statement), or None on failure.
        """
        prompt = (
            "You are a scoring engine for a personality assessment.\n"
            "Given a single statement and the user's free-text answer, rate how "
            "strongly the answer agrees with / supports the statement, as an "
            "INTEGER from 1 to 5:\n"
            "1 = strongly disagrees / no support\n"
            "2 = weak\n"
            "3 = moderate\n"
            "4 = strong\n"
            "5 = very strong agreement / support\n\n"
            f"Statement:\n{statement}\n\n"
            "Return ONLY the value inside a <score> tag, e.g. <score>4</score>. "
            "No other text."
        )
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": f"user answer: {answer}"},
                ],
            )
            save_response_token_usage(
                stage="analysis",
                model_name=self.model or MODEL or "",
                response=response,
            )
            raw = response.choices[0].message.content.strip()
            match = re.search(r"<score>\s*(\d+)\s*</score>", raw, re.DOTALL)
            if not match:
                logger.info("score_statement: AI did not return <score> value")
                return None
            value = int(match.group(1))
            return max(1, min(5, value))
        except Exception as e:
            logger.warning(f"[score_statement] Error: {e}")
            return None

    def scoring_answer(self, question: str, answer: str, list_answers: list) -> dict:
        logger.info(" -- option for SCORING --")
        options_text = json.dumps(list_answers) 
        prompt = BASE_PROMPT.format(question=question, list_answers=options_text)
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": f"user answer: {answer}"}
                ]
            )

            save_response_token_usage(
                stage="analysis",
                model_name=self.model or MODEL or "",
                response=response,
            )

            raw = response.choices[0].message.content.strip()
            match = re.search(r"<score>(.*?)</score>", raw, re.DOTALL)

            if not match:
                logger.info("AI did not return <score> JSON")
                raise ValueError("AI did not return <score> JSON")
            
            result=json.loads(match.group(1).strip())
            logger.info("---- scoring result ---")
            logger.info(result)

            index= get_best_option(result)
            return result["answers"], index
        
        except Exception as e:
            logger.warning(f"[scoring_answer] Error: {e}")
            return {"error": str(e)}, None
