"""Turn bookkeeping for the chat session (aiflow/chat/session.py): tool side
effects, turn finalization and persistence.

The session object carries the per-turn fields (input_text, output_text,
harmful_result, answer_id, ...) these helpers read and reset.
"""
import asyncio
import json
import logging

from asgiref.sync import sync_to_async

from aiflow.consumers.utils.reliability import reliability_store
from aiflow.core.database import create_log, mark_history_interrupted, save_message
from aiflow.core.database.messages import new_step, parse_tool_value, save_turn_messages
from aiflow.core.emotion_helpers import link_user_response_to_emotion
from aiflow.models import ChatMessageType

logger = logging.getLogger(__name__)

HIDDEN_INPUTS = ("", "start_converation")


# ------------------------------------------------------------ message steps
# Each turn's steps (user message, bot text, tool calls) are kept in order on
# session.turn_steps and saved as ChatMessage rows with the turn.

def begin_turn_steps(session):
    session.turn_steps = []
    session.bot_step = None
    if session.input_text not in HIDDEN_INPUTS:
        session.turn_steps.append(new_step(ChatMessageType.USER, session.input_text))


def add_bot_text(session, delta):
    if session.bot_step is None:
        session.bot_step = new_step(ChatMessageType.BOT, "", metadata={"agent": session.current_agent})
        session.turn_steps.append(session.bot_step)
    session.bot_step["content"] += delta


def add_tool_call(session, call_id, name, arguments):
    # Text written after the tool is a separate bot message, so the steps
    # read in the order they happened.
    session.bot_step = None
    session.turn_steps.append(new_step(
        ChatMessageType.TOOL, name,
        tool_name=name,
        tool_call_id=call_id or "",
        tool_input=parse_tool_value(arguments) if arguments else None,
        metadata={"status": "started"},
    ))


def add_tool_output(session, call_id, name, output):
    step = next(
        (s for s in reversed(session.turn_steps)
         if s["type"] == ChatMessageType.TOOL and s.get("tool_call_id") == (call_id or "")
         and s["metadata"]["status"] == "started"),
        None,
    )
    if step is None:
        step = new_step(ChatMessageType.TOOL, name, tool_name=name, tool_call_id=call_id or "", metadata={})
        session.turn_steps.append(step)
    step["tool_output"] = parse_tool_value(output)
    step["metadata"]["status"] = "completed"


def close_steps(steps, interrupted):
    for step in steps:
        if step["type"] == ChatMessageType.TOOL and step["metadata"].get("status") == "started":
            step["metadata"]["status"] = "incomplete"
    if interrupted:
        bot_steps = [s for s in steps if s["type"] == ChatMessageType.BOT]
        if bot_steps:
            bot_steps[-1]["metadata"]["interrupted"] = True
    return steps


async def save_steps(session_key, user_id, turn_id, steps, history_id=None):
    if not steps:
        return
    try:
        await save_turn_messages(session_key, user_id, turn_id, steps, history_id)
    except Exception:
        logger.exception(
            "Failed saving turn messages (session_key=%s turn_id=%s)", session_key, turn_id,
        )


def _as_dict(output) -> dict:
    if isinstance(output, dict):
        return output
    if isinstance(output, str):
        try:
            parsed = json.loads(output)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


async def apply_tool_output(session, tool_name, output):
    """Record a finished tool call on the turn state.

    Returns a client event to send instead of the generic tool_end event
    (submit_game), otherwise None. end_session is handled by the caller,
    since voice and text end a session differently.
    """
    await sync_to_async(create_log)(session_key=session.client_session_id,input_data=None, output_data=output,log_type="Tool",name=tool_name,)

    if tool_name == "fetch_topic":
        logger.info("fetch_topic tool called - marking question fetched")
        session.start_gettoknowyou= True
        # Do NOT reset session.gettoknowyou_start_history_id here.
        # If submit_answer was ALSO called this same turn (finishing
        # a PREVIOUS flow), that old anchor is still needed by
        # save_message below -- clearing it here would wipe it out
        # before it's ever used, silently breaking the link between
        # the new answer and all the History rows in the flow it
        # closes out. The anchor is updated (to the new flow's
        # start) only in _persist_turn, after save_message runs.
        session.question_fetched = True  # Mark that question was just fetched

    if tool_name == "submit_answer":
        logger.info("submit_answer tool called")
        session.finish_gettoknowyou= True
        session.start_gettoknowyou = False

    if tool_name in ("get_best_guardrail", "apply_guardrail"):
        # Only an applied guardrail has a selected id: a candidate list,
        # no_match or an error leaves the turn unflagged.
        guardrail_output = _as_dict(output)
        if guardrail_output.get("selected_guardrail_id"):
            harmful_result = {
                key: value for key, value in guardrail_output.items()
                if key not in ("guardrail_applied", "candidate")
            }
            session.message_is_harmful= True
            session.guardrail_id= harmful_result["selected_guardrail_id"]
            logger.info("Harmful tool called")
            harmful_result["original_text"] = session.input_text
            session.harmful_result= harmful_result

    if tool_name == "submit_answer":
        response_payload = _as_dict(output).get("response")
        answer_id = (
            response_payload.get("answer_id")
            if isinstance(response_payload, dict) else None
        )
        session.answer_id = answer_id

    if tool_name == "submit_game":
        logger.info("Submit Game tool called")
        game_value = output if isinstance(output, dict) else {}
        await sync_to_async(create_log)(
            session_key=session.client_session_id,
            input_data=None,
            output_data=game_value,
            log_type="Game",
            name="submit_game",
        )
        return {
                "type": "submit_game",
                "session_id": session.client_session_id,
                "game_result": output
            }

    elif tool_name == "fetch_recommendation":
        logger.info("--- fetch_recommendation tool called")
        session.recommendation =output

    return None


async def reset_turn(session):
    if session.session_key:
        await reliability_store.clear_turn_state(session.session_key, session.turn_id)

    session.answer_id = None
    session.message_is_harmful = False
    session.guardrail_id = None
    session.recommendation = {}
    session.harmful_result = {}

    session.input_text = ""
    session.output_text = ""
    session.turn_steps = []
    session.bot_step = None
    session.audio_chunks = []
    session.audio_chunks_input = []
    session.start_gettoknowyou = False
    session.finish_gettoknowyou = False
    session.current_turn_interrupted = False

    # NOTE: session.gettoknowyou_start_history_id is intentionally NOT reset
    # here. It must persist across turns until the flow it anchors is
    # actually finished (see _persist_turn) -- otherwise the anchor linking a
    # submit_answer's finish back to the turn where the question was
    # originally fetched is lost.

    # Without Redis (reliability disabled) next_turn_id() always returns 0,
    # which made every turn look like the one just finalized.
    if session.session_key and reliability_store.enabled:
        session.turn_id = await reliability_store.next_turn_id(session.session_key)
    else:
        session.turn_id += 1


async def persist_turn(
    session,
    previous_save,
    save_kwargs,
    last_turn,
    interrupted,
    turn_id,
    steps=(),
    on_saved=None,
    on_failed=None,
):
    """Save a finalized turn and do the bookkeeping that needs its history_id.

    Runs as a background task (see finalize_turn). The turn's own fields were
    captured in save_kwargs (and its message steps in steps) before
    reset_turn cleared them.
    """
    if previous_save is not None:
        await asyncio.gather(previous_save, return_exceptions=True)

    start_gettoknowyou = save_kwargs["start_gettoknowyou"]
    finish_gettoknowyou = save_kwargs["finish_gettoknowyou"]
    # Read only now, after the previous turn's save has updated it, so it
    # holds the anchor from whichever EARLIER turn started the flow that is
    # being finished by this one (if any).
    save_kwargs["gettoknowyou_start_history_id"] = getattr(
        session, "gettoknowyou_start_history_id", None
    )

    try:
        history_id = await save_message(**save_kwargs)
    except Exception as e:
        logger.exception(
            "Failed saving turn message (session_key=%s turn_id=%s): %s",
            session.session_key, turn_id, e,
        )
        # Keep the step-by-step record even when the History row failed.
        await save_steps(save_kwargs["session_key"], save_kwargs["user_id"], turn_id, steps)
        if on_failed is not None:
            try:
                await on_failed()
            except Exception:
                logger.exception("on_failed callback failed (session_key=%s)", session.session_key)
        return

    await save_steps(save_kwargs["session_key"], save_kwargs["user_id"], turn_id, steps, history_id)
    if on_saved is not None:
        try:
            await on_saved(history_id)
        except Exception:
            logger.exception(
                "on_saved callback failed (session_key=%s history_id=%s)",
                session.session_key, history_id,
            )

    last_turn["history_id"] = history_id
    if history_id and last_turn["interrupted"] and not interrupted:
        # The user tapped while save_message was running.
        try:
            await mark_history_interrupted(history_id)
        except Exception:
            logger.exception(
                "Failed marking turn interrupted (session_key=%s history_id=%s)",
                session.session_key, history_id,
            )

    if history_id:
        # Order matters: if BOTH start_gettoknowyou and finish_gettoknowyou
        # are true in this same turn (the agent closed one flow and
        # immediately opened the next), the "finish" branch must NOT clear the
        # anchor -- the "start" branch below needs to (re)point it at this
        # turn's new History row so the NEXT submit_answer can find it.
        if finish_gettoknowyou:
            logger.info(
                "Get-to-know-you flow finished history_id=%s session_key=%s",
                history_id,
                session.client_session_id,
            )
            if not start_gettoknowyou:
                session.gettoknowyou_start_history_id = None

        if start_gettoknowyou:
            session.gettoknowyou_start_history_id = history_id
            logger.info(
                "Get-to-know-you flow started history_id=%s session_key=%s",
                history_id,
                session.client_session_id,
            )

    if history_id and session.user_id and session.session_key:
        try:
            link_fn = sync_to_async(link_user_response_to_emotion)
            await link_fn(session.user_id, session.session_key, history_id)
        except Exception:
            logger.exception(
                "Failed linking response to emotion (session_key=%s)",
                session.session_key,
            )

    if session.session_key:
        finalized = await reliability_store.mark_turn_finalized(
            session.session_key,
            turn_id,
            "agent_end"
        )

        if not finalized:
            logger.info(
                "Skipping duplicate turn finalization (idempotent)",
                extra={
                    "session_key": session.session_key,
                    "turn_id": turn_id
                },
            )


async def finalize_turn(
    session,
    *,
    interrupted=None,
    user_audio=None,
    user_audio_length=0,
    assistant_audio=None,
    event_extra=None,
    user_item_ids=None,
    transcript_status=None,
    on_saved=None,
    on_failed=None,
):
    """Send turn_ended, save the turn in the background and start the next one.

    Returns False when another finalizer already owns this turn.
    interrupted=None reads session.current_turn_interrupted.
    """
    if session.session_key:
        lock_ok = await reliability_store.acquire_finalize_lock(
            session.session_key,
            session.turn_id,
            "agent_end"
        )

        if not lock_ok:
            logger.info(
                "Skipping duplicate turn finalization (lock busy)",
                extra={
                    "session_key": session.session_key,
                    "turn_id": session.turn_id
                },
            )
            return False

    harmful_result = session.harmful_result
    is_harmful = session.message_is_harmful
    if interrupted is None:
        interrupted = getattr(session, "current_turn_interrupted", False)

    topic_tag = None
    rec = session.recommendation

    if isinstance(rec, dict):
        topic_tag = rec.get("topic_category") or rec.get("topic")

    save_kwargs = dict(
        user_id=session.user_id,
        session_key=session.client_session_id,
        question=session.input_text,
        answer=session.output_text,
        user_audio=user_audio,
        assistant_audio=assistant_audio,
        user_audio_length=user_audio_length,
        action="interrupted_turn" if interrupted else "turn_ended",
        recommendation_result=session.recommendation,
        harmful_result=session.harmful_result,
        interrupted=interrupted,
        topic_category=topic_tag,
        message_is_harmful=session.message_is_harmful,
        answer_id=session.answer_id,
        guardrail_id=session.guardrail_id,
        agent_name=session.current_agent,
        start_gettoknowyou=session.start_gettoknowyou,
        finish_gettoknowyou=session.finish_gettoknowyou,
        user_item_ids=user_item_ids,
        transcript_status=transcript_status,
        # gettoknowyou_start_history_id is filled in by
        # persist_turn once the previous turn's save has updated it.
    )

    turn_event = {
        "type": "turn_ended",
        "input_text": (
            session.input_text
            if session.input_text != "start_converation"
            else ""
        ),
        "output_text": session.output_text,
        "harmful_result": harmful_result,
        "is_harmful": is_harmful,
        "interrupted": interrupted,
        "turn_id": session.turn_id,
        **(event_extra or {}),
    }

    # Lets an interrupt that arrives after this turn ended (the client is
    # still playing it from its buffer) flag it as interrupted.
    last_turn = {
        "turn_id": session.turn_id,
        "history_id": None,
        "interrupted": interrupted,
        "turn_end_sent": False,
    }
    session.last_finalized_turn = last_turn

    try:
        await session._send_client_event(turn_event)
    except Exception:
        logger.exception(
            "Failed sending turn_ended before saving (session_key=%s)",
            session.session_key,
        )

    # Save in the background: save_message takes seconds (uploads,
    # embedding, entity extraction) and blocking here stalls every
    # later event. Disconnect waits for pending saves, so a user
    # who hangs up mid-save no longer loses this turn. Saves are
    # chained so get-to-know-you anchors are applied in turn order.
    session.last_save_task = session.track_pending_save(
        persist_turn(
            session,
            getattr(session, "last_save_task", None),
            save_kwargs,
            last_turn,
            interrupted,
            session.turn_id,
            close_steps(list(getattr(session, "turn_steps", [])), interrupted),
            on_saved=on_saved,
            on_failed=on_failed,
        )
    )

    if session.session_key:
        await reliability_store.incr_metric(
            session.session_key,
            "turns_interrupted" if interrupted else "turns_completed"
        )

    await reset_turn(session)
    return True
