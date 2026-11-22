import os
import logging
from pathlib import Path
import asyncio
import time
from dataclasses import dataclass
@dataclass
class UserContext:
    user_id: str
    session_id: str 

from agents.realtime import RealtimeRunner
from agents.realtime.model import RealtimeModelConfig
from agents.realtime.openai_realtime import OpenAIRealtimeWebSocketModel

from aiflow.workflow.agent_logic import get_starting_agent
from aiflow.workflow.agents.base.summary import Summary
from aiflow.tasks.retranscribe import wait_for_unresolved_transcripts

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
    record_prompt_start,
)
from aiflow.core.managers.prompt_fallback import (
    ACCEPTED,
    NO_ANSWER,
    REJECTED,
    InstructionsVerdict,
    PromptRejectedError,
    prompt_attempts,
    provider_token_count,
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
from aiflow.core.managers.vad_config import build_turn_detection

BASE_DIR = Path(__file__).resolve().parent.parent

def str_to_bool(value: str) -> bool:
    return value.lower() in ("true", "1", "yes")

AZURE_OPENAI_KEY = os.getenv("AZURE_OPENAI_KEY")
API_VERSION = os.getenv("API_VERSION")
AZURE_ENDPOINT = os.getenv("AZURE_ENDPOINT")
TRANSCRIPTION_MODEL = os.environ.get("TRANSCRIPTION_MODEL", "whisper-1")
TRANSCRIPTION_LANGUAGE = os.environ.get("TRANSCRIPTION_LANGUAGE", "en")
TRANSCRIPTION_PROMPT = os.environ.get("TRANSCRIPTION_PROMPT","Transcribe this audio accurately in english ONLY")
GPT_MODEL = os.getenv("GPT_MODEL", "gpt-realtime-2")
VAD_TYPE = os.environ.get("VAD_TYPE", "semantic_vad")
VAD_PREFIX_PADDING_MS = int(os.environ.get("VAD_PREFIX_PADDING_MS", 250))
VAD_SILENCE_DURATION_MS = int(os.environ.get("VAD_SILENCE_DURATION_MS", 800))
VAD_INTERRUPT_RESPONSE = str_to_bool(os.environ.get("VAD_INTERRUPT_RESPONSE", "True"))
VAD_CREATE_RESPONSE = str_to_bool(os.environ.get("VAD_CREATE_RESPONSE", "True"))
VOICE_NAME=os.environ.get("VOICE_NAME", "alloy")
REALTIME_CONNECT_TIMEOUT_SECONDS = float(os.getenv("REALTIME_CONNECT_TIMEOUT_SECONDS", "10"))
REALTIME_START_MESSAGE_TIMEOUT_SECONDS = float(os.getenv("REALTIME_START_MESSAGE_TIMEOUT_SECONDS", "10"))
REALTIME_PING_INTERVAL_SECONDS = float(os.getenv("REALTIME_PING_INTERVAL_SECONDS", "20"))
REALTIME_PING_TIMEOUT_SECONDS = float(os.getenv("REALTIME_PING_TIMEOUT_SECONDS", "60"))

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
def _http_status(exc: Exception) -> int | None:
    """Extract the HTTP status code from a websockets InvalidStatus or similar exception."""
    response = getattr(exc, "response", None)
    if response is None:
        return None
    # websockets ≥10: response.status_code; older: response.status_code or .status
    return getattr(response, "status_code", None) or getattr(response, "status", None)

def _log_session_start_error(exc: Exception, session_key: str, user_id: int, *, use_azure: bool) -> None:
    provider = "Azure" if use_azure else "OpenAI"
    status = _http_status(exc)

    if isinstance(exc, asyncio.TimeoutError):
        logger.warning(
            "%s session timed out during connect/handshake (session_key=%s user_id=%s)",
            provider, session_key, user_id,
        )
    
    elif status == 429:
        logger.warning(
            "%s session rate-limited (HTTP 429) (session_key=%s user_id=%s)",
            provider, session_key, user_id,
        )

    elif status is not None:
        logger.error(
            "%s session rejected: HTTP %s (session_key=%s user_id=%s)",
            provider, status, session_key, user_id,
            exc_info=True,
        )

    else:
        logger.exception(
            "Failed to start %s session (session_key=%s user_id=%s)",
            provider, session_key, user_id,
        )


class SessionManager:
    @staticmethod
    async def _load_agent_input(session_key, user_id, token=None, client_time_context=None, *, mark_surfaced=True):
        """Everything the GeneralAgent prompt is built from.
        Returns (agent_input, new_session, db_session)."""
        new_user, user_obj = await get_or_create_user(user_id, token)
        session_data = await get_initial_session_data(session_key, user_obj, user_id)
        # A session with no turns yet starts like a new one (welcome, "Hi
        # Kaion"), even when its row exists: a retry after a failed first
        # connect. With turns, a reconnect resumes: no welcome, the session's
        # history instead, and nothing surfaced or recorded again.
        # (mark_surfaced=False is the mid-session provider rebuild: unchanged.)
        fresh_session = bool(session_data["created"]) or (
            mark_surfaced and not session_data.get("current_session_history")
        )
        mark_surfaced = mark_surfaced and fresh_session

        summaries = session_data['summaries']
        previous_session_analysis = await get_recent_topic_memory(
            user_id=user_id,
            current_session_key=session_key,
        )
        guardrail_taxonomy = await get_guardrail_taxonomy()
        trait_focus_data = await get_user_profile_trait_focus_data(user_id)
        smart_event_today = await get_pending_smart_events(user_obj, mark_surfaced=mark_surfaced)
        user_kpi = await get_kpi_nps_block(user_id)

        # Measured data (profiling service + backend), cached in Redis by a
        # Celery task: reading it never waits on those APIs.
        profile_snapshot = await database_sync_to_async(load_snapshot)(user_id)
        if profile_snapshot is None and mark_surfaced:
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
        # A reconnect is not a new opening, so it records nothing.
        if mark_surfaced:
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
            "new_session": fresh_session,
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
        return agent_input, fresh_session, session_data['session']

    @staticmethod
    def _build_realtime_runner(agent):
        model = OpenAIRealtimeWebSocketModel(
            transport_config={
                "ping_interval": REALTIME_PING_INTERVAL_SECONDS,
                "ping_timeout": REALTIME_PING_TIMEOUT_SECONDS,
                "handshake_timeout": REALTIME_CONNECT_TIMEOUT_SECONDS,
            }
        )
        return RealtimeRunner(agent, model=model)

    @staticmethod
    async def _cleanup_realtime_session(session=None, session_context=None):
        if session:
            try:
                await session.close()
            except Exception:
                logger.debug("Realtime session close failed during cleanup", exc_info=True)
        if session_context:
            try:
                await session_context.__aexit__(None, None, None)
            except Exception:
                logger.debug("Realtime session context close failed during cleanup", exc_info=True)

    @staticmethod
    async def _start_agent(agent_input, session_key, *, event):
        """Build the GeneralAgent and keep on the session what its prompt
        build cut to fit the token limit (nothing is written when it fit)."""
        agent = await asyncio.to_thread(get_starting_agent, agent_input)
        report = agent_input.get("prompt_reduction")
        if report and (report.get("reduced") or report.get("failed")):
            if agent_input.get("new_user"):
                mode = "signup"
            elif agent_input.get("new_session"):
                mode = "login"
            else:
                mode = "resume"
            await database_sync_to_async(record_prompt_reduction)(
                session_key, report, event=event, mode=mode,
            )
        return agent

    @classmethod
    async def _connect_with_prompt_tries(cls, agent_input, session_key, user_id, model_config, *, event):
        """Connect, then make sure the provider accepted the instructions,
        falling back one try at a time on the same connection (see
        prompt_fallback). Returns (session, session_context). On failure the
        caller cleans up session_context, kept on the exception."""
        verdict = InstructionsVerdict()
        session_context = None
        session = None
        tries = []
        attempts = prompt_attempts()
        outcome = "error"
        entry = None
        try:
            for number, attempt in enumerate(attempts, start=1):
                started = time.monotonic()
                via = "connect" if session is None else "update"
                logger.info(
                    "Prompt try %s/%s starting (session_key=%s user_id=%s event=%s try=%s "
                    "version=%s trim=%s via=%s)",
                    number, len(attempts), session_key, user_id, event, attempt["label"],
                    attempt["version"] or "configured", attempt["trim"], via,
                )
                agent_input["prompt_attempt"] = attempt
                agent = await cls._start_agent(agent_input, session_key, event=event)
                if agent is None:
                    raise RuntimeError(f"Agent could not be built for try: {attempt['label']}")
                report = agent_input.get("prompt_reduction") or {}
                built = time.monotonic()
                entry = {
                    "try": number,
                    "label": attempt["label"],
                    "version": report.get("prompt_version"),
                    "trimmed": attempt["trim"],
                    "cut": bool(report.get("reduced")),
                    "our_tokens": report.get("final_tokens"),
                    "via": via,
                    "build_ms": int((built - started) * 1000),
                }
                logger.info(
                    "Prompt try %s/%s built (session_key=%s try=%s our_tokens=%s full_tokens=%s "
                    "cut=%s build_ms=%s)",
                    number, len(attempts), session_key, attempt["label"], entry["our_tokens"],
                    report.get("initial_tokens"), entry["cut"], entry["build_ms"],
                )
                verdict.arm(agent.instructions)

                if session is None:
                    runner = cls._build_realtime_runner(agent)
                    session_context = await runner.run(
                        model_config=model_config,
                        context=UserContext(user_id=user_id, session_id=session_key),
                    )
                    session_context.model.add_listener(verdict)
                    session = await asyncio.wait_for(
                        session_context.__aenter__(),
                        timeout=REALTIME_CONNECT_TIMEOUT_SECONDS,
                    )
                else:
                    await session.update_agent(agent)

                result, error = await verdict.wait()
                entry["result"] = result
                entry["answer_ms"] = int((time.monotonic() - built) * 1000)
                tries.append(entry)

                if result == REJECTED:
                    entry["provider_tokens"] = provider_token_count(error)
                    # The refusal still reaches the event stream; events.py drops it.
                    session.handled_prompt_errors = getattr(session, "handled_prompt_errors", 0) + 1
                    logger.warning(
                        "Prompt try %s/%s refused as too long (session_key=%s try=%s our_tokens=%s "
                        "provider_tokens=%s answer_ms=%s)%s",
                        number, len(attempts), session_key, attempt["label"], entry["our_tokens"],
                        entry["provider_tokens"], entry["answer_ms"],
                        "; trying the next prompt" if number < len(attempts) else "",
                    )
                    continue

                if result == ACCEPTED:
                    logger.info(
                        "Prompt try %s/%s accepted (session_key=%s try=%s our_tokens=%s answer_ms=%s)",
                        number, len(attempts), session_key, attempt["label"], entry["our_tokens"],
                        entry["answer_ms"],
                    )
                else:
                    logger.warning(
                        "Prompt try %s/%s got no answer from the provider in time; going ahead "
                        "with it (session_key=%s try=%s our_tokens=%s answer_ms=%s)",
                        number, len(attempts), session_key, attempt["label"], entry["our_tokens"],
                        entry["answer_ms"],
                    )
                outcome = result
                return session, session_context

            outcome = "all_refused"
            raise PromptRejectedError(
                "Every prompt try was refused as too long "
                f"(provider counts: {[entry.get('provider_tokens') for entry in tries]})"
            )
        except BaseException as exc:
            if entry is not None and entry not in tries:
                # The try failed before the provider answered (build, connect, timeout).
                entry["result"] = f"failed: {type(exc).__name__}"
                tries.append(entry)
            if outcome == "error":
                logger.warning(
                    "Prompt try failed (session_key=%s tries_done=%s error=%s: %s)",
                    session_key, len(tries), type(exc).__name__, exc,
                )
            exc.realtime_session = session
            exc.realtime_session_context = session_context
            raise
        finally:
            if session_context is not None:
                session_context.model.remove_listener(verdict)
            logger.info(
                "Prompt tries done (session_key=%s event=%s outcome=%s used=%s tries=%s)",
                session_key, event, outcome,
                tries[-1]["label"] if tries and outcome in (ACCEPTED, NO_ANSWER) else None,
                [(t["label"], t.get("result"), t.get("our_tokens"), t.get("provider_tokens")) for t in tries],
            )
            if tries:
                await database_sync_to_async(record_prompt_start)(session_key, tries, event=event)

    @classmethod
    async def create_session(
        cls,
        session_key: str,
        user_id: int,
        model_config,
        token: str = None,
        client_time_context: dict | None = None,
    ):
        session_context = None
        session = None
        try:
            agent_input, new_session, db_session = await cls._load_agent_input(
                session_key, user_id, token, client_time_context,
            )

            session_model = GPT_MODEL or db_session.realtime_model or "gpt-realtime-2"
            model_config: RealtimeModelConfig = {
                "initial_model_settings": {
                "model_name": session_model,
                    "voice": VOICE_NAME,
                    "input_audio_transcription": {
                        "model": TRANSCRIPTION_MODEL,
                        "language": TRANSCRIPTION_LANGUAGE,
                    },
                    "turn_detection": build_turn_detection(
                        VAD_TYPE,
                        threshold=0.5,
                        silence_duration_ms=600,
                        prefix_padding_ms=300,
                        interrupt_response=VAD_INTERRUPT_RESPONSE,
                        create_response=VAD_CREATE_RESPONSE,
                    ),
                    "input_audio_format": "pcm16",
                },
            }
            session, session_context = await cls._connect_with_prompt_tries(
                agent_input, session_key, user_id, model_config, event="connect",
            )

            if new_session:
                await asyncio.wait_for(
                    session.send_message("Hi Kaion"),
                    timeout=REALTIME_START_MESSAGE_TIMEOUT_SECONDS,
                )

            return session, session_context, None

        except asyncio.CancelledError as e:
            await cls._cleanup_realtime_session(
                session or getattr(e, "realtime_session", None),
                session_context or getattr(e, "realtime_session_context", None),
            )
            raise

        except Exception as e:
            await cls._cleanup_realtime_session(
                session or getattr(e, "realtime_session", None),
                session_context or getattr(e, "realtime_session_context", None),
            )
            _log_session_start_error(e, session_key, user_id, use_azure=False)

            error = {
                "type": "error",
                "code": "realtime_connect_failed",
                "message": str(e),
            }

            if "429" in str(e):
                error = {
                    "type": "error",
                    "code": "upstream_rate_limit_429",
                    "message": "Too many requests to realtime provider",
                }

            return None, None, error
        
    @classmethod
    async def create_session_azure(
        cls,
        session_key: str,
        user_id: int,
        model_config,
        token: str = None,
        client_time_context: dict | None = None,
    ):
        session_context = None
        session = None
        try:
            agent_input, new_session, _ = await cls._load_agent_input(
                session_key, user_id, token, client_time_context,
            )

            model_config = {
                "api_key": AZURE_OPENAI_KEY,
                "url": AZURE_ENDPOINT,
                "initial_model_settings": {
                    "voice": VOICE_NAME,
                    "input_audio_transcription": {
                        "model": TRANSCRIPTION_MODEL,
                        "language": TRANSCRIPTION_LANGUAGE,
                    },
                    "turn_detection": build_turn_detection(
                        VAD_TYPE,
                        threshold=0.65,
                        silence_duration_ms=450,
                        prefix_padding_ms=250,
                        interrupt_response=VAD_INTERRUPT_RESPONSE,
                        create_response=VAD_CREATE_RESPONSE,
                    ),
                },
            }

            session, session_context = await cls._connect_with_prompt_tries(
                agent_input, session_key, user_id, model_config, event="connect",
            )
            if new_session:
                await asyncio.wait_for(
                    session.send_message("Hi Kaion"),
                    timeout=REALTIME_START_MESSAGE_TIMEOUT_SECONDS,
                )

            return session, session_context, None

        except asyncio.CancelledError as e:
            await cls._cleanup_realtime_session(
                session or getattr(e, "realtime_session", None),
                session_context or getattr(e, "realtime_session_context", None),
            )
            raise

        except Exception as e:
            await cls._cleanup_realtime_session(
                session or getattr(e, "realtime_session", None),
                session_context or getattr(e, "realtime_session_context", None),
            )
            _log_session_start_error(e, session_key, user_id, use_azure=True)

            error = {
                "type": "error",
                "code": "realtime_connect_failed",
                "message": str(e),
            }

            if "429" in str(e):
                error = {
                    "type": "error",
                    "code": "upstream_rate_limit_429",
                    "message": "Too many requests to realtime provider",
                }

            return None, None, error

    @classmethod
    async def rebuild_session(cls, session_key: str, user_id: int, token: str = None, *, use_azure: bool = False):
        session_context = None
        session = None
        try:
            logger.info(
                "Rebuilding provider session: session_key=%s user_id=%s use_azure=%s",
                session_key, user_id, use_azure,
            )
            # No client_time_context on rebuild: the stored client clock is
            # from connect time and would be stale here, so build_prompt
            # recomputes "now" in the user's zone instead.
            # Reconnect: do not stamp events as surfaced (avoid a network blip
            # burning an event's "before"/"after" mention).
            agent_input, _, db_session = await cls._load_agent_input(
                session_key, user_id, token, None, mark_surfaced=False,
            )

            if use_azure:
                model_config = {
                    "api_key": AZURE_OPENAI_KEY,
                    "url": AZURE_ENDPOINT,
                    "initial_model_settings": {
                        "voice": VOICE_NAME,
                        "input_audio_transcription": {
                            "model": TRANSCRIPTION_MODEL,
                            "language": TRANSCRIPTION_LANGUAGE,
                        },
                        "turn_detection": build_turn_detection(
                            VAD_TYPE,
                            threshold=0.65,
                            silence_duration_ms=450,
                            prefix_padding_ms=250,
                            interrupt_response=VAD_INTERRUPT_RESPONSE,
                            create_response=VAD_CREATE_RESPONSE,
                        ),
                    },
                }

            else:
                session_model = GPT_MODEL or db_session.realtime_model or "gpt-realtime-2"
                model_config: RealtimeModelConfig = {
                    "initial_model_settings": {
                        "model_name": session_model,
                        "voice": VOICE_NAME,
                        "input_audio_transcription": {
                            "model": TRANSCRIPTION_MODEL,
                            "language": TRANSCRIPTION_LANGUAGE,
                        },
                        "turn_detection": build_turn_detection(
                            VAD_TYPE,
                            threshold=0.5,
                            silence_duration_ms=600,
                            prefix_padding_ms=300,
                            interrupt_response=VAD_INTERRUPT_RESPONSE,
                            create_response=VAD_CREATE_RESPONSE,
                        ),
                        "input_audio_format": "pcm16",
                    },
                }

            session, session_context = await cls._connect_with_prompt_tries(
                agent_input, session_key, user_id, model_config, event="rebuild",
            )

            return session, session_context, None

        except asyncio.CancelledError as e:
            await cls._cleanup_realtime_session(
                session or getattr(e, "realtime_session", None),
                session_context or getattr(e, "realtime_session_context", None),
            )
            raise

        except Exception as e:
            await cls._cleanup_realtime_session(
                session or getattr(e, "realtime_session", None),
                session_context or getattr(e, "realtime_session_context", None),
            )
            _log_session_start_error(e, session_key, user_id, use_azure=use_azure)
            return None, None, e

    @classmethod
    async def close_session(cls, session_key: str, ended_at=None):
        """Summary and analyses for a session the user has left. ended_at is
        when they left, for a close-out that runs after the reconnect window."""
        try:
            is_ready = await is_session_ready_for_analysis(session_key)

            if is_ready:
                await wait_for_unresolved_transcripts(session_key)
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

                await close_session_db(session_key, summary_text, None, ended_at=ended_at)

                from aiflow.tasks.session_close import finalize_session_analysis
                finalize_session_analysis.delay(session_key)

                # Per-session personality analyses (previously the nightly
                # batch cron). Separate task so neither blocks the other.
                from aiflow.tasks.analysis import generate_analysis_for_session
                generate_analysis_for_session.delay(session_key)

                logger.info("Session closed, analysis queued (session_key=%s)", session_key)
    
            else:
                logger.warning("Session not ready for summary (session_key=%s)", session_key)
                await close_session_db(session_key, None, None, ended_at=ended_at)
    
        except Exception:
            logger.exception(
                "Failed to generate summary while closing session (session_key=%s)",
                session_key,
            )

    @classmethod
    async def end_or_suspend_session(cls, session_key: str, expires_at=None, *, suspended=False):
        """On disconnect: keep the session open for a reconnect for
        RECONNECT_WINDOW_SECONDS and close it out after that; a session that
        is not ACTIVE any more (END SESSION, idle) is closed out now.

        suspended=True: the consumer already called suspend_session_db at the
        start of disconnect (so a quick reconnect is not refused while the
        provider connection closes) and passes its result as expires_at."""
        from aiflow.core.database.sessions import suspend_session_db

        if not suspended:
            try:
                expires_at = await suspend_session_db(session_key)
            except Exception:
                logger.exception("Could not suspend session, closing it now (session_key=%s)", session_key)
                expires_at = None

        if expires_at is None:
            await cls.close_session(session_key)
            return

        try:
            from datetime import timedelta
            from aiflow.tasks.session_close import finalize_suspended_session
            finalize_suspended_session.apply_async(
                args=[session_key], eta=expires_at + timedelta(seconds=5),
            )
            logger.info(
                "Session close-out scheduled for %s (session_key=%s)",
                expires_at.isoformat(), session_key,
            )
        except Exception:
            # The nightly deactivate cron closes out what was not scheduled.
            logger.exception(
                "Could not schedule the session close-out (session_key=%s)", session_key,
            )
