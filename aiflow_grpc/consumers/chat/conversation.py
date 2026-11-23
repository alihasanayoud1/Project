"""The text conversation behind one chat session: agent, run context and the
message history sent to the model on every turn.

With the Realtime model the provider kept the conversation; with a text model
we keep it here and send it with each request.
"""
import logging

from agents import Agent, ToolsToFinalOutputResult
from agents.models.openai_responses import OpenAIResponsesModel

from aiflow.ai_config import TEXT_MODEL, USE_BEDROCK
from aiflow.workflow.prompts.realtime.kps import KPS_MODE_PROMPT

logger = logging.getLogger(__name__)

# User turns kept in the history sent to the model. Long-term context lives in
# the system prompt (summaries, entities), so older turns can be dropped.
TEXT_HISTORY_TURNS = 20


def build_text_model():
    if not TEXT_MODEL:
        raise RuntimeError("TEXT_MODEL must be set for text chat sessions")

    # Bedrock: the Converse API (through LiteLLM). Chat calls on Bedrock's
    # OpenAI-compatible endpoint (bedrock-mantle) hang without a reply.
    if USE_BEDROCK:
        from aiflow.workflow.agents.llm_clients import bedrock_text_model

        return bedrock_text_model()

    from aiflow.workflow.agents.llm_clients import OPENAI_ASYNC_CLIENT

    return OpenAIResponsesModel(model=TEXT_MODEL, openai_client=OPENAI_ASYNC_CLIENT)


def trim_history(items: list, max_turns: int = TEXT_HISTORY_TURNS) -> list:
    """Keep the last max_turns user turns. Cuts only at a user message, so a
    tool call is never separated from its output."""
    if max_turns <= 0:
        return list(items)
    user_starts = [
        i for i, item in enumerate(items)
        if isinstance(item, dict) and item.get("role") == "user"
    ]
    if len(user_starts) <= max_turns:
        return list(items)
    return list(items[user_starts[-max_turns]:])


class TextConversation:
    def __init__(self, general_agent, context, *, has_reply=None, model=None):
        """general_agent: the GeneralAgent built for this session (its name,
        prompt and tools are reused as is). has_reply: callable telling
        whether the current turn already wrote text (see _stop_at_end_session)."""
        self.context = context
        self.history: list = []
        self.model_name = TEXT_MODEL
        self._has_reply = has_reply or (lambda: True)
        self.base_instructions = general_agent.instructions
        self.agent = Agent(
            name=general_agent.name,
            instructions=self.base_instructions,
            tools=list(general_agent.tools),
            model=model or build_text_model(),
            tool_use_behavior=self._stop_at_end_session,
        )

    def _stop_at_end_session(self, ctx, tool_results):
        # The farewell is written before end_session is called, so stop there
        # rather than letting the model reply again. If the model called it
        # without writing a goodbye, run once more so the user gets one.
        if self._has_reply() and any(r.tool.name == "end_session" for r in tool_results):
            return ToolsToFinalOutputResult(is_final_output=True, final_output=None)
        return ToolsToFinalOutputResult(is_final_output=False)

    def set_kps_mode(self, enable: bool):
        instructions = (
            KPS_MODE_PROMPT + "\n\n" + self.base_instructions
            if enable else self.base_instructions
        )
        self.agent = self.agent.clone(instructions=instructions)

    def set_history(self, items: list):
        self.history = trim_history(items)
