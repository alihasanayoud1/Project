import openai
import os
import re
import json
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.prompts.base.scoring_prompt import BASE_PROMPT, DIRECTION_RULES, STRENGTH_RULES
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

        Returns an integer 1-5 (5 = the answer strongly agrees with the
        statement), or None when the answer does not answer the statement or
        scoring fails -- a non-answer must never be saved as disagreement.
        """
        prompt = (
            "You are a scoring engine for a personality assessment.\n"
            "Given a single statement and the user's free-text answer, rate how "
            "much the USER AGREES with the statement, as an INTEGER from 1 to 5:\n"
            "1 = strongly disagrees\n"
            "2 = disagrees\n"
            "3 = mixed: partly agrees and partly disagrees\n"
            "4 = agrees\n"
            "5 = strongly agrees\n\n"
            "Return none instead of a number when the answer does not let you "
            "rate the statement: the user gave no reply, declined, said they "
            "don't know or didn't answer, the reply is too vague or unclear to "
            "tell, or it is about a different behaviour than the statement. "
            "Lack of support is NOT disagreement: never use 1 or 2 for it.\n"
            + DIRECTION_RULES
            + STRENGTH_RULES
            + f"\nStatement:\n{statement}\n\n"
            "Return ONLY the value inside a <score> tag, e.g. <score>4</score> "
            "or <score>none</score>. No other text."
        )
        value = self._ask_score(prompt, answer, "score_statement")
        return None if value is None else max(1, min(5, value))

    def score_choice(self, question: str, answer: str, options: list) -> int:
        """Pick the ONE option (Enneagram 8-point forced choice) that best
        matches the user's free-text answer.

        ``options`` are ``{"label", "value"}`` dicts ordered from strongly
        agreeing with statement A to strongly agreeing with statement B.
        Returns the chosen option's value, or None when the answer shows no
        preference or scoring fails -- a non-answer is never saved.
        """
        listed = "\n".join(f"{o['value']} = {o['label']}" for o in options)
        prompt = (
            "You are a scoring engine for a personality assessment.\n"
            "The user was asked a question with two opposite statements and "
            "answered in free text. Choose the ONE option below that best "
            "matches the user's answer. The options run from strongly agreeing "
            "with the first statement to strongly agreeing with the second.\n"
            "Use a 'Neutral, leaning to' option when the user only slightly "
            "prefers one side. There is no middle option: pick the side the "
            "user leans to, never both.\n"
            "Return none instead of a number when the answer does not let you "
            "choose: no reply, declined, don't know, too vague, or about "
            "something else.\n"
            + DIRECTION_RULES
            + STRENGTH_RULES
            + f"\nQuestion:\n{question}\n\nOptions:\n{listed}\n\n"
            "Return ONLY the option number inside a <score> tag, e.g. "
            "<score>3</score> or <score>none</score>. No other text."
        )
        value = self._ask_score(prompt, answer, "score_choice")
        return value if value in {o["value"] for o in options} else None

    def _ask_score(self, prompt: str, answer: str, caller: str):
        """Send the prompt + answer and parse <score>N</score>; None for
        <score>none</score>, a missing tag or any error."""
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
            if re.search(r"<score>\s*none\s*</score>", raw, re.IGNORECASE):
                logger.info(f"{caller}: answer does not address the question")
                return None
            match = re.search(r"<score>\s*(\d+)\s*</score>", raw, re.DOTALL)
            if not match:
                logger.info(f"{caller}: AI did not return <score> value")
                return None
            return int(match.group(1))
        except Exception as e:
            logger.warning(f"[{caller}] Error: {e}")
            return None

    def scoring_answer(self, question: str, answer: str, list_answers: list) -> dict:
        logger.info(" -- option for SCORING --")
        options_text = json.dumps(list_answers) 
        prompt = BASE_PROMPT.format(question=question, list_answers=options_text)
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"user answer: {answer}"}
        ]
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
            )
            save_response_token_usage(
                stage="analysis",
                model_name=self.model or MODEL or "",
                response=response,
            )
            raw = response.choices[0].message.content.strip()
            if re.fullmatch(r"<score>\s*none\s*</score>", raw, re.IGNORECASE):
                logger.info("scoring_answer: response does not answer the options")
                return [], None
            match = re.search(r"<score>(.*?)</score>", raw, re.DOTALL)
            if not match:
                raise ValueError("AI did not return <score> JSON")

            result = json.loads(match.group(1).strip())
            logger.info("---- scoring result ---")
            logger.info(result)
            # Options may describe compatible traits. Keep each supported
            # rating, even when several options score above 3.
            return result["answers"], get_best_option(result)

        except Exception as e:
            logger.warning(f"[scoring_answer] Error: {e}")
            return {"error": str(e)}, None
