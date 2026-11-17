import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock

from aiflow.workflow.agents.base.json_llm import ainvoke_json_object


class FactExtractLoggingTest(IsolatedAsyncioTestCase):
    async def test_extract_uses_json_mode_and_logs_failure(self):
        llm = MagicMock()
        bound = MagicMock()
        bound.ainvoke = AsyncMock(side_effect=json.JSONDecodeError("bad", "", 0))
        llm.bind.return_value = bound
        logger = MagicMock()

        parsed, response = await ainvoke_json_object(
            llm, "prompt", user_id=1, logger=logger
        )

        self.assertEqual(parsed, {})
        self.assertIsNone(response)
        llm.bind.assert_called_once_with(response_format={"type": "json_object"})
        bound.ainvoke.assert_awaited()
        logger.exception.assert_called_once()

    async def test_extract_returns_parsed_json_on_success(self):
        llm = MagicMock()
        bound = MagicMock()
        reply = MagicMock()
        reply.content = '{"job": "nurse"}'
        bound.ainvoke = AsyncMock(return_value=reply)
        llm.bind.return_value = bound
        logger = MagicMock()

        parsed, response = await ainvoke_json_object(
            llm, "prompt", user_id=1, logger=logger
        )

        self.assertEqual(parsed, {"job": "nurse"})
        self.assertIs(response, reply)
        logger.exception.assert_not_called()
