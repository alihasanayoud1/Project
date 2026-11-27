import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiflow.consumers.utils import rate_limit_retry as rlr
from aiflow.consumers.utils.agent_mode import _agent_busy
from aiflow.models import ChatErrorCode


def _response(status="failed", code="inference_rate_limit_exceeded", response_id="resp_1"):
    response = {"id": response_id, "status": status}
    if code:
        response["status_details"] = {"error": {"code": code, "message": "slow down"}}
    return response


def _session(**overrides):
    session = SimpleNamespace(
        session_key="session_test_1",
        turn_id=3,
        session_active=True,
        session_ending=False,
        response_in_progress=False,
        current_response_id="resp_1",
        rate_limit_retries=0,
        rate_limit_retry_pending=False,
        rate_limit_retry_task=None,
        user_id=7,
        session=SimpleNamespace(model=SimpleNamespace(send_event=AsyncMock())),
        _send_client_event=AsyncMock(),
    )
    for key, value in overrides.items():
        setattr(session, key, value)
    return session


@patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 0.0)
@patch.object(rlr, "RATE_LIMIT_RETRY_MAX", 2)
@patch.object(rlr.reliability_store, "incr_metric", new_callable=AsyncMock)
class RateLimitRetryTest(IsolatedAsyncioTestCase):

    def setUp(self):
        # No DB here: capture the ChatMessage error rows instead of writing them.
        # AsyncMock because the real save_error_message is async
        # (@database_sync_to_async) and must be awaited directly.
        patcher = patch.object(rlr, "save_error_message", new_callable=AsyncMock)
        self.saved = patcher.start()
        self.addCleanup(patcher.stop)

    def _saved_actions(self):
        return [c.kwargs["details"]["action"] for c in self.saved.call_args_list]

    async def _done(self, session, response):
        await rlr.handle_response_done(session, response)
        task = session.rate_limit_retry_task
        if task:
            await task

    def test_detects_only_failed_rate_limited_replies(self, _metric):
        self.assertTrue(rlr.is_rate_limited_response(_response()))
        self.assertTrue(rlr.is_rate_limited_response(_response(code="rate_limit_exceeded")))
        self.assertFalse(rlr.is_rate_limited_response(_response(status="completed")))
        self.assertFalse(rlr.is_rate_limited_response(_response(code="server_error")))
        self.assertFalse(rlr.is_rate_limited_response(_response(status="cancelled", code=None)))
        self.assertFalse(rlr.is_rate_limited_response(None))

    def test_backoff_doubles_and_is_capped(self, _metric):
        with patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 1.0), \
                patch.object(rlr, "RATE_LIMIT_RETRY_MAX_DELAY_SECONDS", 3.0):
            self.assertEqual([rlr.retry_delay(n) for n in (1, 2, 3)], [1.0, 2.0, 3.0])

    async def test_rate_limited_reply_is_requested_again(self, _metric):
        session = _session()
        await self._done(session, _response())
        session.session.model.send_event.assert_awaited_once()
        sent = session.session.model.send_event.await_args.args[0]
        self.assertEqual(sent.message, {"type": "response.create"})
        self.assertEqual(session.rate_limit_retries, 1)
        self.assertFalse(session.rate_limit_retry_pending)

    async def test_agent_stays_busy_while_waiting_for_the_retry(self, _metric):
        session = _session()
        with patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 10.0):
            await rlr.handle_response_done(session, _response())
            self.assertTrue(_agent_busy(session))
            rlr.cancel_rate_limit_retry(session, "test")
        self.assertFalse(_agent_busy(session))

    async def test_completed_reply_resets_the_budget(self, _metric):
        session = _session()
        await self._done(session, _response())
        await self._done(session, _response(status="completed", code=None, response_id="resp_2"))
        self.assertEqual(session.rate_limit_retries, 0)

    async def test_gives_up_after_the_max_and_tells_the_client(self, _metric):
        session = _session()
        await self._done(session, _response())
        await self._done(session, _response())
        await self._done(session, _response())  # third failure: budget of 2 used
        self.assertEqual(session.session.model.send_event.await_count, 2)
        session._send_client_event.assert_awaited_once()
        sent = session._send_client_event.await_args.args[0]
        self.assertEqual(sent["type"], "error")
        self.assertEqual(sent["code"], ChatErrorCode.RATE_LIMIT)
        self.assertFalse(sent["fatal"])
        self.assertEqual(session.rate_limit_retries, 0)
        # One error row per failed reply, the last one marks the give-up.
        self.assertEqual(self._saved_actions(), ["retrying", "retrying", "gave_up"])

    async def test_each_failed_reply_is_saved_as_a_rate_limit_chat_message(self, _metric):
        session = _session()
        await self._done(session, _response())
        self.saved.assert_called_once()
        args, kwargs = self.saved.call_args
        self.assertEqual(args[0], "session_test_1")
        self.assertEqual(args[1], 7)
        self.assertEqual(args[2], ChatErrorCode.RATE_LIMIT)
        self.assertEqual(kwargs["turn_id"], 3)
        self.assertFalse(kwargs["fatal"])
        self.assertEqual(kwargs["details"]["attempt"], 1)
        self.assertEqual(kwargs["details"]["response_id"], "resp_1")
        self.assertEqual(kwargs["details"]["provider_error_code"], "inference_rate_limit_exceeded")

    async def test_failed_save_does_not_stop_the_retry(self, _metric):
        session = _session()
        self.saved.side_effect = RuntimeError("db down")
        await self._done(session, _response())
        session.session.model.send_event.assert_awaited_once()

    async def test_skipped_when_a_newer_reply_exists(self, _metric):
        session = _session()
        with patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 0.05):
            await rlr.handle_response_done(session, _response())
            session.current_response_id = "resp_newer"
            await session.rate_limit_retry_task
        session.session.model.send_event.assert_not_awaited()
        self.assertFalse(session.rate_limit_retry_pending)

    async def test_skipped_while_another_reply_is_in_progress(self, _metric):
        session = _session()
        with patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 0.05):
            await rlr.handle_response_done(session, _response())
            session.response_in_progress = True
            await session.rate_limit_retry_task
        session.session.model.send_event.assert_not_awaited()

    async def test_user_speech_cancels_the_pending_retry(self, _metric):
        session = _session()
        with patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 10.0):
            await rlr.handle_response_done(session, _response())
            task = session.rate_limit_retry_task
            rlr.cancel_rate_limit_retry(session, "user_speech_started", keep_budget=True)
            with self.assertRaises(asyncio.CancelledError):
                await task
        session.session.model.send_event.assert_not_awaited()
        self.assertFalse(session.rate_limit_retry_pending)
        # The failed try still counts toward the give-up.
        self.assertEqual(session.rate_limit_retries, 1)

    async def test_disconnect_resets_the_budget(self, _metric):
        session = _session()
        with patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 10.0):
            await rlr.handle_response_done(session, _response())
            rlr.cancel_rate_limit_retry(session, "disconnect")
        self.assertEqual(session.rate_limit_retries, 0)

    async def test_user_talking_over_failures_still_gets_the_busy_message(self, _metric):
        # session_1795606398437395_1: the user kept talking while every reply
        # was rate-limited; the budget was reset on each speech, so the busy
        # message never came. Now it does once the budget (2 here) is used.
        session = _session()
        with patch.object(rlr, "RATE_LIMIT_RETRY_BASE_SECONDS", 10.0):
            for _ in range(3):
                await rlr.handle_response_done(session, _response())
                rlr.cancel_rate_limit_retry(session, "user_speech_started", keep_budget=True)
        session._send_client_event.assert_awaited_once()
        self.assertEqual(session._send_client_event.await_args.args[0]["code"], ChatErrorCode.RATE_LIMIT)
        self.assertEqual(self._saved_actions(), ["retrying", "retrying", "gave_up"])

    async def test_error_row_save_is_awaited(self, _metric):
        session = _session()
        await self._done(session, _response())
        self.saved.assert_awaited_once()

    async def test_not_retried_when_session_is_closing(self, _metric):
        session = _session(session_ending=True)
        await self._done(session, _response())
        self.assertIsNone(session.rate_limit_retry_task)
        session.session.model.send_event.assert_not_awaited()
        self.assertEqual(self._saved_actions(), ["not_retried_session_closing"])

    async def test_other_failures_are_left_alone(self, _metric):
        session = _session()
        await self._done(session, _response(code="server_error"))
        self.assertIsNone(session.rate_limit_retry_task)
        self.assertEqual(session.rate_limit_retries, 0)
        self.saved.assert_not_called()

    async def test_send_failure_falls_back_to_listening(self, _metric):
        session = _session()
        session.session.model.send_event.side_effect = RuntimeError("socket closed")
        with patch.object(rlr, "on_response_done", new_callable=AsyncMock) as back:
            await self._done(session, _response())
        back.assert_awaited_once()
        self.assertFalse(session.rate_limit_retry_pending)
