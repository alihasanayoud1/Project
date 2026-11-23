import asyncio
import base64
import time
import urllib.parse

from django.core.management.base import BaseCommand

from aiflow import ai_config

REQUEST_TIMEOUT = 60  # seconds for the whole agent run


def _key_window(api_key):
    """Issue time and lifetime of a short-term Bedrock API key (a presigned
    URL in base64); None for long-term keys."""
    try:
        url = base64.b64decode(api_key.removeprefix("bedrock-api-key-") + "==").decode()
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        return query["X-Amz-Date"][0], query["X-Amz-Expires"][0]
    except Exception:
        return None


def _bedrock_model():
    """The model the chat agent uses on Bedrock (see bedrock_text_model)."""
    from aiflow.workflow.agents.llm_clients import bedrock_text_model

    model = bedrock_text_model()
    return model.model, model


def _openai_model():
    from agents.models.openai_chatcompletions import OpenAIChatCompletionsModel
    from aiflow.workflow.agents.llm_clients import OPENAI_ASYNC_CLIENT

    return ai_config.TEXT_MODEL, OpenAIChatCompletionsModel(
        model=ai_config.TEXT_MODEL, openai_client=OPENAI_ASYNC_CLIENT
    )


class Command(BaseCommand):
    help = "Print the AI settings in use and run one small agent (with a tool call) on TEXT_MODEL."

    def handle(self, *args, **options):
        self.stdout.write(f"AI_PROVIDER      {ai_config.AI_PROVIDER}")
        self.stdout.write(f"TEXT_MODEL       {ai_config.TEXT_MODEL!r}")
        self.stdout.write(f"EMBEDDING_MODEL  {ai_config.EMBEDDING_MODEL}")
        self.stdout.write(f"BATCH_ENABLED    {ai_config.BATCH_ENABLED}")
        if ai_config.USE_BEDROCK:
            self.stdout.write(f"BEDROCK_REGION   {ai_config.BEDROCK_REGION}")
            window = _key_window(ai_config.BEDROCK_API_KEY or "")
            if window:
                self.stdout.write(f"BEDROCK_API_KEY  short-term, issued {window[0]}, valid {window[1]}s")
            else:
                self.stdout.write(f"BEDROCK_API_KEY  {'set (long-term)' if ai_config.BEDROCK_API_KEY else 'MISSING (AWS credential chain)'}")
        else:
            self.stdout.write(f"OPENAI_API_KEY   {'set' if ai_config.OPENAI_API_KEY else 'MISSING'}")

        if not ai_config.TEXT_MODEL:
            self.stdout.write(self.style.ERROR("FAILED: TEXT_MODEL is not set"))
            return

        try:
            from agents import Agent, Runner, ToolCallItem, function_tool

            model_id, model = _bedrock_model() if ai_config.USE_BEDROCK else _openai_model()
        except ImportError as e:
            self.stdout.write(self.style.ERROR(f'FAILED: {e}; pip install "openai-agents[litellm]"'))
            return

        @function_tool
        def get_order_status(order_id: str) -> str:
            """Get the status of an order by its ID."""
            orders = {
                "1001": "Your order has been shipped.",
                "1002": "Your order is being processed.",
            }
            return orders.get(order_id, "Order not found.")

        agent = Agent(
            name="check_ai",
            instructions="Use get_order_status when the user asks about an order. Answer in one short sentence.",
            model=model,
            tools=[get_order_status],
        )

        self.stdout.write(f"\nRUN agent model={model_id} (timeout {REQUEST_TIMEOUT}s)")
        started = time.monotonic()
        try:
            # wait_for: a stuck request would otherwise look like a hang.
            result = asyncio.run(asyncio.wait_for(
                Runner.run(agent, "What is the status of order 1001?"),
                REQUEST_TIMEOUT,
            ))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"FAILED after {time.monotonic() - started:.1f}s: {e!r}"))
            return

        tool_called = any(isinstance(item, ToolCallItem) for item in result.new_items)
        self.stdout.write(self.style.SUCCESS(f"OK in {time.monotonic() - started:.1f}s: {result.final_output!r}"))
        self.stdout.write(f"tool call        {'yes' if tool_called else 'NO (model answered without the tool)'}")
