import logging
from pathlib import Path
import asyncio
from dataclasses import dataclass
@dataclass
class UserContext:
    user_id: str
    session_id: str 

from aiflow.workflow.agent_logic import get_starting_agent
from aiflow.workflow.agents.base.summary import Summary

from aiflow.core.managers.smart_event import get_pending_smart_events
from aiflow.core.managers.session_context import build_session_context
from aiflow.core.database.user_model import drop_entity_paths
from aiflow.core.database.enneagram import latest_enneagram_hypotheses
from aiflow.core.external.profile_snapshot import load_snapshot
from aiflow.core.managers.measured_profile import apply_profile
from aiflow.core.database.sessions import (
    record_session_detail,
    record_opening_decision,
    record_prompt_reduction,
)
from channels.db import database_sync_to_async

from aiflow.core.database import (
    get_or_create_user,
    fetch_history,
    get_initial_session_data,
    is_session_ready_for_analysis,
    close_session_db,
    get_user_profile_trait_focus_data,
    get_kpi_nps_block,
    get_recent_topic_memory,
    get_guardrail_taxonomy
)

BASE_DIR = Path(__file__).resolve().parent.parent

summary_generator = Summary()
logger = logging.getLogger(__name__)
def link_answer_to_history(history_id, answer):
    """
    Link a single History row (already known to the caller) to a given
    Answer instance. This is a direct, explicit link -- no time-window
    or id-range heuristics -- because the caller already knows exactly
    which history row this answer belongs to.

    Returns True if a History row was updated, False otherwise.
    """
    if not history_id or not answer:
        logger.warning(
            "[link_answer_to_history] Missing history_id=%s or answer=%s",
            history_id, answer,
        )
        return False

    from aiflow.models import History

    updated = History.objects.filter(id=history_id).update(answer=answer)

    if not updated:
        logger.warning(
            "[link_answer_to_history] No History row found for id=%s",
            history_id,
        )

    return bool(updated)
class SessionManager:
    @staticmethod
    async def _load_agent_input(session_key, user_id, token=None, client_time_context=None):
        """Everything the GeneralAgent prompt is built from.
        Returns (agent_input, new_session)."""
        new_user, user_obj = await get_or_create_user(user_id, token)
        session_data = await get_initial_session_data(session_key, user_obj, user_id)

        summaries = session_data['summaries']
        previous_session_analysis = await get_recent_topic_memory(
            user_id=user_id,
            current_session_key=session_key,
        )
        guardrail_taxonomy = await get_guardrail_taxonomy()
        trait_focus_data = await get_user_profile_trait_focus_data(user_id)
        smart_event_today = await get_pending_smart_events(user_obj)
        user_kpi = await get_kpi_nps_block(user_id)
        new_session = bool(session_data['created'])

        # Measured data (profiling service + backend), cached in Redis by a
        # Celery task: reading it never waits on those APIs.
        profile_snapshot = await database_sync_to_async(load_snapshot)(user_id)
        if profile_snapshot is None and new_session:
            try:
                from aiflow.tasks.profile_snapshot import refresh_profile_snapshot
                await database_sync_to_async(refresh_profile_snapshot.delay)(user_id, session_key)
            except Exception:
                logger.exception("Could not queue a profile snapshot refresh (user_id=%s)", user_id)

        # User model + opening decision (Orchestration §7 / §8).
        session_context = await database_sync_to_async(build_session_context)(
            user_id,
            smart_events=smart_event_today,
            last_summary=summaries[0],
            previous_session_at=session_data.get("previous_session_at"),
            new_user=bool(new_user),
            session_key=session_key,
            profile_snapshot=profile_snapshot,
        )
        # The top two Enneagram types from the personality analysis, given to
        # KAION as tentative hypotheses inside the user model block.
        session_context["enneagram"] = await database_sync_to_async(latest_enneagram_hypotheses)(
            user_id, snapshot=profile_snapshot,
        )
        # Measured profile, and whether the user is insight-ready (Scenario D / E).
        apply_profile(session_context, profile_snapshot)
        # Only a new session is a new opening; resuming one records nothing.
        if new_session:
            await database_sync_to_async(record_opening_decision)(
                session_key, session_context["opening"], new_user=bool(new_user),
            )
            if session_context["enneagram"]:
                await database_sync_to_async(record_session_detail)(
                    session_key, "enneagram_hypotheses", session_context["enneagram"],
                )
            if profile_snapshot:
                await database_sync_to_async(record_session_detail)(
                    session_key, "profile_snapshot", {
                        "fetched_at": profile_snapshot.get("fetched_at"),
                        "sources": profile_snapshot.get("sources"),
                        "insight_ready": (session_context.get("insight") or {}).get("ready"),
                        "facets": len(profile_snapshot.get("facets") or []),
                    },
                )
        # Facts the user rejected stop shaping the conversation (§15), and
        # stale dynamic facts (old health notes, past vacation plans) stay in
        # the user model but out of the prompt.
        user_entities = drop_entity_paths(
            session_data['entities'],
            list(session_context["rejected_entity_paths"])
            + list(session_context.get("stale_entity_paths") or []),
        )

        user_timezone = (
            (client_time_context or {}).get("timezone")
            or session_data.get("timezone", "UTC")
        )

        agent_input = {
            "session_key": session_key,
            "user_id": user_id,
            "new_user": new_user,
            "new_session": session_data['created'],
            "last_summary": summaries[0],
            "user_entities": user_entities,
            "session_context": session_context,
            "other_summaries": summaries[1:],
            "user_full_name": "",
            "trait_focus_data": trait_focus_data,
            "smart_events": smart_event_today,
            "welcome_history": session_data['welcome_history'],
            "current_session_history": session_data.get('current_session_history', []),
            "user_kpi": user_kpi,
            "previous_session_analysis": previous_session_analysis,
            "guardrail_taxonomy": guardrail_taxonomy,
            "user_timezone": user_timezone,
            "current_time_context": client_time_context,
            "previous_session_at": session_data.get("previous_session_at"),
            "created_at": session_data.get('created_at'),
            "conversation_time": session_data.get('conversation_time'),
            "mind_state": session_data.get('mind_state'),
        }
        return agent_input, session_data['created']

    @classmethod
    async def create_text_session(
        cls,
        session_key: str,
        user_id: int,
        token: str = None,
        client_time_context: dict | None = None,
        *,
        has_reply=None,
    ):
        """Build the text conversation for a chat session (no provider socket:
        each turn is its own model request). Returns
        (TextConversation | None, new_session, error | None)."""
        from aiflow.consumers.chat.conversation import TextConversation

        try:
            agent_input, new_session = await cls._load_agent_input(
                session_key, user_id, token, client_time_context,
            )
            agent_input["modality"] = "text"
            general_agent = get_starting_agent(agent_input)
            # Keep on the session what the prompt build cut to fit the token
            # limit, lowest priority first (nothing is written when it fit).
            report = agent_input.get("prompt_reduction")
            if report and (report.get("reduced") or report.get("failed")):
                if agent_input.get("new_user"):
                    mode = "signup"
                elif agent_input.get("new_session"):
                    mode = "login"
                else:
                    mode = "resume"
                await database_sync_to_async(record_prompt_reduction)(
                    session_key, report, event="connect", mode=mode,
                )
            if general_agent is None:
                raise RuntimeError("Failed to build the conversation agent")

            conversation = TextConversation(
                general_agent,
                UserContext(user_id=user_id, session_id=session_key),
                has_reply=has_reply,
            )
            return conversation, new_session, None

        except asyncio.CancelledError:
            raise

        except Exception as e:
            logger.exception(
                "Failed to start text session (session_key=%s user_id=%s)",
                session_key, user_id,
            )
            return None, False, {
                "type": "error",
                "code": "session_create_failed",
                "message": str(e),
            }

    @classmethod
    async def close_session(cls, session_key: str):
        try:
            is_ready = await is_session_ready_for_analysis(session_key)

            if is_ready:
                conversation_text, _ = await fetch_history(session_key)

                try:
                    summary_text = await asyncio.to_thread(
                        summary_generator.create_summary, conversation_text
                    )
                except Exception:
                    logger.warning(
                        "Summary generation failed (session_key=%s)",
                        session_key, exc_info=True,
                    )
                    summary_text = None

                await close_session_db(session_key, summary_text, None)

                from aiflow.tasks.session_close import finalize_session_analysis
                finalize_session_analysis.delay(session_key)

                logger.info("Session closed, analysis queued (session_key=%s)", session_key)
    
            else:
                logger.warning("Session not ready for summary (session_key=%s)", session_key)
                await close_session_db(session_key, None, None)
    
        except Exception:
            logger.exception(
                "Failed to generate summary while closing session (session_key=%s)",
                session_key,
            )
