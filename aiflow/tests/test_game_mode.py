"""Games: four events from the app (game_start, game_play_start,
game_play_end, game_end). Nothing goes into the system prompt: each event
puts a system note into the conversation, then KAION speaks. The KPS screen
still uses a block on top of the prompt; one screen at a time."""

import asyncio
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from aiflow.consumers.utils import game_events
from aiflow.consumers.utils.game_events import (
    GAME_PAGE_END_AFTER_PLAY_NOTE,
    GAME_PAGE_END_NOTE,
    GAME_PAGE_START_NOTE,
    handle_game_event,
    on_user_turn,
    restore_game_context,
)
from aiflow.consumers.utils.handlers import (
    KPS_END_PROMPT,
    KPS_MODE_PROMPT,
    current_screen_mode,
    handle_kps_mode,
)

BASE = "BASE PROMPT"
GAME = SimpleNamespace(
    title="Memory Match", title_en="Memory Match", game_key="memory_match",
    description="Flip cards and find the pairs.", description_en=None,
    cognitive_skills="Working Memory", may_help_with="Remembering things",
)


class FakeRealtimeSession:
    def __init__(self):
        self._current_agent = SimpleNamespace(instructions=BASE)
        self.sent_events = []
        self.model = SimpleNamespace(send_event=self._send_event)

    async def _send_event(self, event):
        self.sent_events.append(event.message)

    async def update_agent(self, agent):
        self._current_agent = agent


class FakeConsumer:
    def __init__(self):
        self.session = FakeRealtimeSession()
        self.session_key = "s1"
        self.kps_mode = False
        self.game_mode = False
        self.current_game = None
        self.game_question_open = False
        self.response_in_progress = False
        self.pending_mode_reply = False
        self.pending_mode_reply_events = None
        self.awaiting_mode_reply = False
        self.client_events = []
        self.errors = []

    async def _send_client_event(self, event):
        self.client_events.append(event["type"])

    async def send_error_event(self, **kwargs):
        self.errors.append(kwargs)

    @property
    def instructions(self):
        return self.session._current_agent.instructions

    @property
    def sent(self):
        return self.session.sent_events


def run(coro):
    return asyncio.run(coro)


def note_text(event):
    assert event["type"] == "conversation.item.create"
    assert event["other_data"]["item"]["role"] == "system"
    return event["other_data"]["item"]["content"][0]["text"]


async def found(*names):
    return GAME


async def not_found(*names):
    return None


async def no_interrupt(session):
    return None


def game_event(consumer, msg_type, **msg):
    with mock.patch.object(game_events, "find_game_exact", found):
        run(handle_game_event(consumer, msg_type, {"type": msg_type, **msg}))


class GameEventsTest(SimpleTestCase):
    def test_game_start_offers_a_game_without_touching_the_prompt(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        self.assertEqual(consumer.instructions, BASE)
        self.assertEqual(consumer.client_events, ["game_started"])
        self.assertEqual(current_screen_mode(consumer), "game")
        self.assertTrue(consumer.awaiting_mode_reply)
        note, reply = consumer.sent
        self.assertEqual(note_text(note), GAME_PAGE_START_NOTE)
        self.assertEqual(reply, {"type": "response.create"})

    def test_game_play_start_explains_the_game_from_the_games_table(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_start", game_name="Memory Match")
        self.assertEqual(consumer.client_events, ["game_started", "game_play_started"])
        self.assertEqual(consumer.current_game["name"], "Memory Match")
        self.assertEqual(consumer.current_game["key"], "memory_match")
        text = note_text(consumer.sent[2])
        self.assertIn('opened the game "Memory Match"', text)
        self.assertIn("Flip cards and find the pairs.", text)
        self.assertIn("Working Memory", text)
        self.assertEqual(consumer.sent[3], {"type": "response.create"})
        self.assertEqual(consumer.instructions, BASE)

    def test_unknown_game_is_still_explained_by_its_name(self):
        consumer = FakeConsumer()
        with mock.patch.object(game_events, "find_game_exact", not_found):
            run(handle_game_event(consumer, "game_play_start",
                                  {"type": "game_play_start", "game_name": "Space Dash"}))
        text = note_text(consumer.sent[0])
        self.assertIn('"Space Dash"', text)
        self.assertNotIn("About the game", text)
        # Opening a game also means the user is on the games page.
        self.assertTrue(consumer.game_mode)

    def test_game_play_start_needs_a_game(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_play_start")
        self.assertEqual(consumer.errors[0]["code"], "invalid_game_event")
        self.assertEqual(consumer.sent, [])

    def test_game_play_end_asks_how_it_went(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_start", game_key="memory_match")
        game_event(consumer, "game_play_end")
        self.assertEqual(consumer.client_events[-1], "game_play_ended")
        self.assertIsNone(consumer.current_game)
        self.assertTrue(consumer.game_question_open)
        self.assertIn('finished the game "Memory Match"', note_text(consumer.sent[4]))
        self.assertEqual(consumer.sent[5], {"type": "response.create"})

    def test_game_play_end_without_a_game_only_acknowledges(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_end")
        self.assertEqual(consumer.client_events, ["game_started", "game_play_ended"])
        self.assertEqual(len(consumer.sent), 2)  # only the opener

    def test_game_end_carries_on_the_conversation(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_end")
        self.assertEqual(consumer.client_events, ["game_started", "game_ended"])
        self.assertIsNone(current_screen_mode(consumer))
        self.assertEqual(note_text(consumer.sent[2]), GAME_PAGE_END_NOTE)
        self.assertEqual(consumer.sent[3], {"type": "response.create"})

    def test_game_end_right_after_the_question_does_not_talk_over_it(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_start", game_name="Memory Match")
        game_event(consumer, "game_play_end")
        sent_before = len(consumer.sent)
        game_event(consumer, "game_end")
        self.assertEqual(len(consumer.sent), sent_before + 1)  # a note, no reply
        self.assertEqual(note_text(consumer.sent[-1]), GAME_PAGE_END_AFTER_PLAY_NOTE)

    def test_game_end_after_the_user_answered_speaks_again(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_start", game_name="Memory Match")
        game_event(consumer, "game_play_end")
        on_user_turn(consumer)
        game_event(consumer, "game_end")
        self.assertEqual(note_text(consumer.sent[-2]), GAME_PAGE_END_NOTE)
        self.assertEqual(consumer.sent[-1], {"type": "response.create"})

    def test_game_end_while_the_question_is_pending_goes_before_it(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_start", game_name="Memory Match")
        consumer.response_in_progress = True
        with mock.patch.object(game_events, "handle_client_interrupt", no_interrupt):
            game_event(consumer, "game_play_end")
            game_event(consumer, "game_end")
        self.assertTrue(consumer.pending_mode_reply)
        events = consumer.pending_mode_reply_events
        self.assertIn("finished the game", note_text(events[0]))
        self.assertEqual(note_text(events[1]), GAME_PAGE_END_AFTER_PLAY_NOTE)
        self.assertEqual(events[2], {"type": "response.create"})

    def test_reply_in_progress_waits_for_it_to_end(self):
        consumer = FakeConsumer()
        consumer.response_in_progress = True
        with mock.patch.object(game_events, "handle_client_interrupt", no_interrupt):
            game_event(consumer, "game_start")
        self.assertTrue(consumer.pending_mode_reply)
        self.assertEqual(consumer.sent, [])
        self.assertEqual(note_text(consumer.pending_mode_reply_events[0]), GAME_PAGE_START_NOTE)

    def test_repeated_events_are_only_acknowledged(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_start", game_name="Memory Match")
        game_event(consumer, "game_play_start", game_name="Memory Match")
        self.assertEqual(len(consumer.sent), 4)  # one opener, one explanation
        game_event(consumer, "game_end")
        game_event(consumer, "game_end")
        self.assertEqual(consumer.client_events[-2:], ["game_ended", "game_ended"])
        self.assertEqual(len(consumer.sent), 6)

    def test_one_screen_at_a_time(self):
        consumer = FakeConsumer()
        run(handle_kps_mode(consumer, True))
        game_event(consumer, "game_start")
        self.assertEqual(consumer.instructions, BASE)  # the KPS block left
        self.assertFalse(consumer.kps_mode)
        self.assertTrue(consumer.game_mode)
        run(handle_kps_mode(consumer, True))
        self.assertTrue(consumer.instructions.startswith(KPS_MODE_PROMPT))
        self.assertFalse(consumer.game_mode)
        self.assertIsNone(consumer.current_game)

    def test_restore_after_rebuild_repeats_the_context_without_a_reply(self):
        consumer = FakeConsumer()
        game_event(consumer, "game_start")
        game_event(consumer, "game_play_start", game_name="Memory Match")
        consumer.session = FakeRealtimeSession()
        run(restore_game_context(consumer))
        (note,) = consumer.sent
        self.assertIn('still on the games page, playing "Memory Match"', note_text(note))


class KpsScreenTest(SimpleTestCase):
    def test_kps_start_and_end(self):
        consumer = FakeConsumer()
        run(handle_kps_mode(consumer, True))
        self.assertTrue(consumer.instructions.startswith(KPS_MODE_PROMPT))
        run(handle_kps_mode(consumer, False))
        self.assertEqual(consumer.instructions, BASE)
        self.assertEqual(consumer.client_events, ["kps_started", "kps_ended"])
        closing = consumer.sent[3]
        self.assertEqual(
            closing["other_data"]["response"]["instructions"],
            KPS_END_PROMPT + "\n\n" + BASE,
        )


class GameNotesTest(SimpleTestCase):
    def test_notes_use_the_game_tools(self):
        self.assertIn("fetch_game(user_signal)", GAME_PAGE_START_NOTE)
        self.assertIn(
            "submit_game(game_key, game_name, game_description, game_image)",
            GAME_PAGE_START_NOTE,
        )

    def test_prompt_budget_only_reserves_the_kps_block(self):
        from aiflow.workflow.agents.realtime import general_agent

        largest = max(
            general_agent._count_tokens(block + "\n\n")
            for block in (KPS_MODE_PROMPT, KPS_END_PROMPT)
        )
        hard = (general_agent.PROVIDER_INSTRUCTIONS_TOKEN_LIMIT
                - general_agent.PROMPT_TOKEN_SAFETY_MARGIN - largest)
        with mock.patch.object(general_agent, "MAX_PROMPT_TOKENS", 10 ** 6):
            self.assertEqual(general_agent._prompt_token_limit(), hard)
