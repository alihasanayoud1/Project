"""Session-end synthesis (Conversation Orchestration §13): what one
conversation changed in the user model."""

import json
import logging

from aiflow.ai_config import TEXT_MODEL
from aiflow.core.database.tokens import save_response_token_usage
from aiflow.workflow.prompts.base.session_synthesis_prompt import BASE_PROMPT

logger = logging.getLogger(__name__)

MODEL = TEXT_MODEL
MAX_CONVERSATION_CHARS = 24000

LIST_FIELDS = (
    "new_facts", "observations", "hypotheses", "validations", "rejections",
    "goal_changes", "progress", "open_loops", "closed_open_loops", "objective_signal_links",
)


def _normalise(raw):
    result = {field: raw.get(field) if isinstance(raw.get(field), list) else [] for field in LIST_FIELDS}
    result["meaningful"] = bool(raw.get("meaningful"))
    result["initial_synthesis_offered"] = bool(raw.get("initial_synthesis_offered"))
    if not result["meaningful"]:
        # Nothing to learn from this session; keep only the offer flag.
        result = {field: [] for field in LIST_FIELDS} | {
            "meaningful": False,
            "initial_synthesis_offered": result["initial_synthesis_offered"],
        }
    return result


class SessionSynthesis:
    def __init__(self, model=MODEL):
        from aiflow.workflow.agents.llm_clients import OPENAI_CLIENT
        self.client = OPENAI_CLIENT
        self.model = model

    def synthesize(self, conversation_text: str, existing_model: list, today: str,
                   objective_data: str = "", taxonomy: str = "") -> dict | None:
        """Returns the normalised synthesis, or None when the model call fails."""
        if not conversation_text.strip():
            return None
        if len(conversation_text) > MAX_CONVERSATION_CHARS:
            # Keep the end: commitments and outcomes cluster there.
            conversation_text = conversation_text[-MAX_CONVERSATION_CHARS:]

        user_content = (
            f"TODAY: {today}\n\n"
            f"EXISTING MODEL:\n{json.dumps(existing_model, ensure_ascii=False)}\n\n"
            f"TAXONOMY:\n{taxonomy or '(none)'}\n\n"
            f"OBJECTIVE DATA:\n{objective_data or '(none)'}\n\n"
            f"CONVERSATION:\n{conversation_text}"
        )
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": BASE_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
            )
            save_response_token_usage(
                stage="session_synthesis",
                model_name=self.model or MODEL or "",
                response=response,
            )
            raw = json.loads(response.choices[0].message.content or "{}")
        except Exception:
            logger.exception("Session synthesis failed")
            return None
        if not isinstance(raw, dict):
            return None
        return _normalise(raw)
