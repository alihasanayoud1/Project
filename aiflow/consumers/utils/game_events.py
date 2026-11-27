"""The four games events from the app, on the same socket and session:

    game_start       the user opened the games page   -> KAION offers a game
    game_play_start  the user opened a game           -> KAION explains it
                     ({"game_name": ..., "game_key": ...}, at least one)
    game_play_end    the user finished that game      -> KAION asks how it went
    game_end         the user left the games page     -> KAION carries on

Nothing is added to the system prompt. Each event puts a short system message
into the conversation (texts in prompts/<version>/game_mode.py) and asks KAION
to reply; the note stays in the conversation for the turns that follow.
"""

import logging

from aiflow.consumers.utils.force_end_turn import handle_client_interrupt
from aiflow.consumers.utils.handlers import (
    apply_mode_instructions,
    request_mode_reply,
)
from aiflow.core.database.game import find_game_exact
from aiflow.workflow.prompts.version import prompt_module
from agents.realtime.model_inputs import RealtimeModelSendRawMessage

logger = logging.getLogger(__name__)

_GAME_PROMPTS = prompt_module("game_mode")
GAME_PAGE_START_NOTE = _GAME_PROMPTS.GAME_PAGE_START_NOTE
GAME_PAGE_RESTORE_NOTE = _GAME_PROMPTS.GAME_PAGE_RESTORE_NOTE
GAME_PLAY_START_NOTE = _GAME_PROMPTS.GAME_PLAY_START_NOTE
GAME_PLAY_END_NOTE = _GAME_PROMPTS.GAME_PLAY_END_NOTE
GAME_PAGE_END_NOTE = _GAME_PROMPTS.GAME_PAGE_END_NOTE
GAME_PAGE_END_AFTER_PLAY_NOTE = _GAME_PROMPTS.GAME_PAGE_END_AFTER_PLAY_NOTE

GAME_EVENTS = ("game_start", "game_play_start", "game_play_end", "game_end")
_ACKS = {
    "game_start": "game_started",
    "game_play_start": "game_play_started",
    "game_play_end": "game_play_ended",
    "game_end": "game_ended",
}


def system_note(text):
    """conversation.item.create with `text` as a system message. The SDK
    sends a raw message's `other_data` as the event's fields."""
    return {
        "type": "conversation.item.create",
        "other_data": {
            "item": {
                "type": "message",
                "role": "system",
                "content": [{"type": "input_text", "text": text}],
            }
        },
    }


async def _send_note(session, text):
    await session.session.model.send_event(
        RealtimeModelSendRawMessage(message=system_note(text))
    )


async def _reply_with_note(session, text):
    """The note, then KAION speaks without a user message. A reply still in
    progress is stopped first; the provider rejects a new response until it
    has ended, so then both are sent on its response.done (events.py)."""
    events = [system_note(text), {"type": "response.create"}]
    if getattr(session, "response_in_progress", False):
        await handle_client_interrupt(session)
    if getattr(session, "response_in_progress", False):
        session.pending_mode_reply = True
        session.pending_mode_reply_events = events
    else:
        session.pending_mode_reply = False
        session.pending_mode_reply_events = None
        await request_mode_reply(session, events)


async def _add_note_without_reply(session, text):
    """A note for KAION's next reply, without making it speak now. If a reply
    is waiting to be requested, the note goes in just before it."""
    pending = getattr(session, "pending_mode_reply_events", None)
    if getattr(session, "pending_mode_reply", False) and pending:
        pending.insert(len(pending) - 1, system_note(text))
    else:
        await _send_note(session, text)


async def _enter_games_page(session):
    """The games page is the active screen; the KPS block, if any, leaves the
    prompt (one screen at a time)."""
    if getattr(session, "kps_mode", False):
        await apply_mode_instructions(session.session, None)
        session.kps_mode = False
    session.game_mode = True


def _game_details(game):
    if game is None:
        return ""
    lines = []
    description = game.description_en or game.description
    if description:
        lines.append(f"About the game: {description.strip()}")
    if game.cognitive_skills:
        lines.append(f"Skills it trains: {game.cognitive_skills.strip()}")
    if game.may_help_with:
        lines.append(f"May help with: {game.may_help_with.strip()}")
    return "\n".join(lines)


async def _find_game(game_name, game_key):
    try:
        return await find_game_exact(game_key, game_name)
    except Exception:
        logger.exception("Game lookup failed (game_key=%s game_name=%s)", game_key, game_name)
        return None


def clear_game_state(session):
    """Leaving the games page some other way (e.g. opening the KPS screen)."""
    session.game_mode = False
    session.current_game = None
    session.game_question_open = False


def on_user_turn(session):
    """The user spoke or wrote: the "how did the game go?" question is answered."""
    session.game_question_open = False


async def handle_game_event(session, msg_type, msg):
    ack = {"type": _ACKS[msg_type]}
    try:
        if msg_type == "game_start":
            if getattr(session, "game_mode", False):
                await session._send_client_event(ack)  # already there
                return
            await _enter_games_page(session)
            session.current_game = None
            await session._send_client_event(ack)
            await _reply_with_note(session, GAME_PAGE_START_NOTE)

        elif msg_type == "game_play_start":
            game_key = (msg.get("game_key") or "").strip()
            game_name = (msg.get("game_name") or "").strip()
            if not (game_key or game_name):
                await session.send_error_event(
                    message="game_play_start needs game_name or game_key",
                    code="invalid_game_event",
                )
                return
            current = getattr(session, "current_game", None) or {}
            if current.get("requested") == (game_key, game_name):
                await session._send_client_event(ack)  # same game again
                return
            game = await _find_game(game_name, game_key)
            name = game_name or (game.title_en or game.title if game else "") or game_key
            await _enter_games_page(session)
            session.current_game = {
                "key": game_key or (game.game_key if game else ""),
                "name": name,
                "requested": (game_key, game_name),
            }
            session.game_question_open = False
            await session._send_client_event(ack)
            await _reply_with_note(
                session,
                GAME_PLAY_START_NOTE.format(game_name=name, game_details=_game_details(game)),
            )

        elif msg_type == "game_play_end":
            current = getattr(session, "current_game", None) or {}
            name = (msg.get("game_name") or "").strip() or current.get("name") or (
                (msg.get("game_key") or "").strip()
            )
            session.current_game = None
            await session._send_client_event(ack)
            if not name:
                return  # no game was being played: nothing to ask about
            session.game_question_open = True
            await _reply_with_note(session, GAME_PLAY_END_NOTE.format(game_name=name))

        elif msg_type == "game_end":
            if not getattr(session, "game_mode", False):
                await session._send_client_event(ack)  # not on the games page
                return
            question_open = getattr(session, "game_question_open", False)
            clear_game_state(session)
            await session._send_client_event(ack)
            if question_open:
                # KAION just asked how the game went and the user has not
                # answered yet: do not talk over that question.
                await _add_note_without_reply(session, GAME_PAGE_END_AFTER_PLAY_NOTE)
            else:
                await _reply_with_note(session, GAME_PAGE_END_NOTE)

        logger.info(
            "Game event %s (session_key=%s game=%s)",
            msg_type, session.session_key, getattr(session, "current_game", None),
        )

    except Exception as e:
        logger.exception("Game event %s failed (session_key=%s)", msg_type, session.session_key)
        await session.send_error_event(
            message=f"{msg_type} failed",
            code="game_mode_failed",
            details=str(e),
        )


async def restore_game_context(session):
    """After the provider session is rebuilt the conversation notes are gone:
    tell KAION again that the user is on the games page (no reply)."""
    if not getattr(session, "game_mode", False):
        return
    current = getattr(session, "current_game", None) or {}
    playing = f', playing "{current["name"]}"' if current.get("name") else ""
    await _send_note(session, GAME_PAGE_RESTORE_NOTE.format(playing=playing))
