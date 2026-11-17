"""Find the real Realtime limit on session instructions, and whether tool
descriptions share it.

Sends short session.update requests to the Realtime provider and searches
for the largest instructions it accepts. No model reply is requested and no
user data is used. Run it on a server that has the provider credentials:

    python manage.py check_prompt_limits --provider azure
    python manage.py check_prompt_limits --provider openai

Three searches:
  1. one small tool                          → the limit on instructions
  2. + 6 tools of ~1,000 tokens each         → if the limit drops by about that
                                               much, tools share the limit
  3. the service's real voice-session tools  → the room really left for the prompt
"""

import asyncio
import json
import os

import websockets
from django.core.management.base import BaseCommand, CommandError

from aiflow.workflow.agents.realtime.general_agent import (
    PROVIDER_INSTRUCTIONS_TOKEN_LIMIT,
    _count_tokens,
    general_agent_tools,
)

FILLER_SENTENCE = "Keep each reply short, warm and focused on what the user says. "
TOOL_DESCRIPTION_SENTENCE = "Use this tool only when the user clearly asks for it, and follow these steps. "
LONG_TOOLS = 6
LONG_TOOL_TOKENS = 1000
SEARCH_LOW = 4000
SEARCH_HIGH = 64000
SEARCH_STEP = 250
SAFETY_MARGIN = 500
RESPONSE_TIMEOUT_SECONDS = 30


class ProviderUnreachable(Exception):
    """The provider could not be reached, so a probe says nothing about the limit."""


def text_of_tokens(sentence: str, tokens: int) -> str:
    """`sentence` repeated until the text has at least `tokens` tokens."""
    per_sentence = max(1, _count_tokens(sentence))
    text = sentence * max(1, tokens // per_sentence)
    while _count_tokens(text) < tokens:
        text += sentence
    return text


def _tool(name: str, description: str, parameters: dict | None = None) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": parameters or {"type": "object", "properties": {"note": {"type": "string"}}},
    }


def small_tools() -> list[dict]:
    return [_tool("check_small", "Returns nothing. Used only for this check.")]


def long_tools() -> list[dict]:
    description = text_of_tokens(TOOL_DESCRIPTION_SENTENCE, LONG_TOOL_TOKENS)
    return small_tools() + [_tool(f"check_long_{n}", description) for n in range(1, LONG_TOOLS + 1)]


def live_tools() -> list[dict]:
    """The voice session's tools in the form the provider receives them."""
    return [
        _tool(
            getattr(tool, "name", ""),
            getattr(tool, "description", "") or "",
            getattr(tool, "params_json_schema", None),
        )
        for tool in general_agent_tools()
    ]


def tools_tokens(tools: list[dict]) -> int:
    """Tokens of the tool definitions as sent (names, descriptions, parameters)."""
    return _count_tokens(json.dumps(tools))


def session_update(instructions: str, tools: list[dict]) -> dict:
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "output_modalities": ["text"],
            "instructions": instructions,
            "tools": tools,
        },
    }


def _connection(provider: str):
    if provider == "azure":
        url, key = os.getenv("AZURE_ENDPOINT"), os.getenv("AZURE_OPENAI_KEY")
        if not (url and key):
            raise CommandError("AZURE_ENDPOINT and AZURE_OPENAI_KEY are required")
        return url, {"api-key": key}
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise CommandError("OPENAI_API_KEY is required")
    model = os.getenv("GPT_MODEL") or "gpt-realtime-2"
    return f"wss://api.openai.com/v1/realtime?model={model}", {"Authorization": f"Bearer {key}"}


async def _probe(url: str, headers: dict, message: dict) -> tuple[bool, str]:
    """(accepted, detail) for one session.update. Raises ProviderUnreachable."""
    try:
        async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
            async with asyncio.timeout(RESPONSE_TIMEOUT_SECONDS):
                await ws.send(json.dumps(message))
                while True:
                    event = json.loads(await ws.recv())
                    if event.get("type") == "session.updated":
                        return True, ""
                    if event.get("type") == "error":
                        return False, json.dumps(event.get("error"))[:300]
    except (TimeoutError, OSError, websockets.exceptions.WebSocketException) as exc:
        raise ProviderUnreachable(f"{type(exc).__name__}: {exc}"[:300]) from exc


def search_limit(probe, low=SEARCH_LOW, high=SEARCH_HIGH, step=SEARCH_STEP) -> dict:
    """Largest instructions size (tokens) that probe(size) accepts, to within
    `step`. probe returns (accepted, detail). Returns accepted, rejected
    (smallest refused size seen, or None) and the refusal detail."""
    ok, detail = probe(low)
    if not ok:
        return {"accepted": None, "rejected": low, "error": detail}
    ok, detail = probe(high)
    if ok:
        return {"accepted": high, "rejected": None, "error": ""}
    accepted, rejected, error = low, high, detail
    while rejected - accepted > step:
        middle = (accepted + rejected) // 2
        ok, detail = probe(middle)
        if ok:
            accepted = middle
        else:
            rejected, error = middle, detail
    return {"accepted": accepted, "rejected": rejected, "error": error}


def verdict(base: dict, with_long: dict, extra_tokens: int) -> str:
    if base["accepted"] is None or with_long["accepted"] is None:
        return "Inconclusive: even the smallest size was refused. See the errors above."
    if base["rejected"] is None:
        return f"Inconclusive: no limit found up to {SEARCH_HIGH} tokens."
    drop = base["accepted"] - with_long["accepted"]
    if drop >= 0.75 * extra_tokens:
        return f"Tool text SHARES the limit (adding {extra_tokens} tokens of tools lowered it by {drop})."
    if drop <= 0.25 * extra_tokens:
        return f"Tool text does NOT count (adding {extra_tokens} tokens of tools lowered it by only {drop})."
    return f"Partly: adding {extra_tokens} tokens of tools lowered the limit by {drop}."


class Command(BaseCommand):
    help = "Find the Realtime instructions limit and whether tool descriptions share it."

    def add_arguments(self, parser):
        parser.add_argument("--provider", choices=["azure", "openai"], default="azure")

    def _search(self, url, headers, label, tools):
        def probe(size):
            instructions = text_of_tokens(FILLER_SENTENCE, size)
            return asyncio.run(_probe(url, headers, session_update(instructions, tools)))

        try:
            result = search_limit(probe)
        except ProviderUnreachable as exc:
            raise CommandError(f"{label}: provider unreachable — {exc}") from exc
        accepted = result["accepted"]
        rejected = result["rejected"]
        self.stdout.write(
            f"{label} (tools {tools_tokens(tools)} tokens): "
            f"largest accepted {accepted if accepted is not None else 'none'}, "
            f"first refused {rejected if rejected is not None else f'none up to {SEARCH_HIGH}'}"
        )
        if result["error"]:
            self.stdout.write(f"   refusal: {result['error']}")
        return result

    def handle(self, *args, **options):
        url, headers = _connection(options["provider"])
        self.stdout.write(f"Code currently assumes {PROVIDER_INSTRUCTIONS_TOKEN_LIMIT} tokens.\n")

        small, long_, live = small_tools(), long_tools(), live_tools()
        base = self._search(url, headers, "1. One small tool", small)
        with_long = self._search(url, headers, "2. Plus 6 long tools", long_)
        real = self._search(url, headers, "3. The service's real tools", live)

        extra = tools_tokens(long_) - tools_tokens(small)
        self.stdout.write(self.style.SUCCESS(f"\nResult: {verdict(base, with_long, extra)}"))
        if real["accepted"] is not None and real["rejected"] is not None:
            self.stdout.write(self.style.SUCCESS(
                f"Room for the prompt with today's tools: about {real['accepted']} tokens; "
                f"a safe budget is about {real['accepted'] - SAFETY_MARGIN}."
            ))
