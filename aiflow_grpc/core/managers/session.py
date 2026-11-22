import os
import logging
from pathlib import Path
import asyncio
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

from aiflow.core.managers.smart_event import get_pending_smart_events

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
REALTIME_CONNECT_TIMEOUT_SECONDS = float(os.getenv("REALTIME_CONNECT_TIMEOUT_SECONDS", "2"))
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

            # await get_and_update_missing_trait_focus(user_id,session_key)
            new_user, user_obj = await get_or_create_user(user_id, token)
            session_data = await get_initial_session_data(session_key, user_obj, user_id)

            # logger.info(
            #     "Session data retrieved: session_key=%s user_id=%s new_session=%s",
            #     session_key, user_id, session_data,
            # )
            user_full_name = f""
            # f"{user_obj.first_name}"

            new_session = session_data['created']
            db_session = session_data['session']
            summaries = session_data['summaries']
            user_entities = session_data['entities']
            user_mind_state = session_data['mind_state']
            welcome_history= session_data['welcome_history']
            current_session_history = session_data.get('current_session_history', [])
            previous_session_analysis = await get_recent_topic_memory(
                user_id=user_id,
                current_session_key=session_key,
            )
            guardrail_taxonomy = await get_guardrail_taxonomy()
            print("======= current_session_history =========")
            print(current_session_history)
            trait_focus_data = await get_user_profile_trait_focus_data(user_id)
            smart_event_today= await get_pending_smart_events(user_obj)
            user_kpi = await get_kpi_nps_block(user_id)
            
            last_summary = summaries[0]
            other_summaries = summaries[1:]

            user_timezone = (
                (client_time_context or {}).get("timezone")
                or session_data.get("timezone", "UTC")
            )

            agent = get_starting_agent({
                "session_key": session_key,
                "user_id": user_id,
                "new_user": new_user,
                "new_session": new_session,
                "last_summary": last_summary,
                "user_entities": user_entities,
                "other_summaries": other_summaries,
                "user_full_name": user_full_name,
                "trait_focus_data": trait_focus_data,
                "smart_events": smart_event_today,
                "welcome_history": welcome_history,
                "current_session_history": current_session_history,
                "user_kpi": user_kpi,
                "previous_session_analysis": previous_session_analysis,
                "guardrail_taxonomy": guardrail_taxonomy,
                "user_timezone": user_timezone,
                "current_time_context": client_time_context,
                "previous_session_at": session_data.get("previous_session_at"),
                "created_at": session_data.get('created_at'),
                "conversation_time": session_data.get('conversation_time'),
                "mind_state": session_data.get('mind_state'),
            })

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
            runner = cls._build_realtime_runner(agent)
            context = UserContext(
                user_id=user_id,
                session_id=session_key
            )
            session_context = await runner.run(
                model_config=model_config,
                context=context
            )
            session = await asyncio.wait_for(
                session_context.__aenter__(),
                timeout=REALTIME_CONNECT_TIMEOUT_SECONDS,
            )

            if new_session:
                await asyncio.wait_for(
                    session.send_message("Hi Kaion"),
                    timeout=REALTIME_START_MESSAGE_TIMEOUT_SECONDS,
                )

            return session, session_context, None
        
        except asyncio.CancelledError:
            await cls._cleanup_realtime_session(session, session_context)
            raise

        except Exception as e:
            await cls._cleanup_realtime_session(session, session_context)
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
            new_user, user_obj = await get_or_create_user(user_id, token)
            session_data = await get_initial_session_data(session_key, user_obj, user_id)
            # logger.info(
            #     "Session data retrieved (Azure): session_key=%s user_id=%s new_session=%s",
            #     session_key, user_id, session_data['created'],
            # )
            user_full_name = ""
            # f"{user_obj.first_name}"
            new_session = session_data['created']
            db_session = session_data['session']
            summaries = session_data['summaries']
            user_entities = session_data['entities']
            user_mind_state = session_data['mind_state']
            welcome_history= session_data['welcome_history']
            current_session_history = session_data.get('current_session_history', [])
            guardrail_taxonomy = await get_guardrail_taxonomy()
            previous_session_analysis = await get_recent_topic_memory(
                user_id=user_id,
                current_session_key=session_key,
            )
            print("======= guardrail_taxonomy =========")
            print(guardrail_taxonomy)
            print("======= current_session_history =========")
            print(previous_session_analysis)
            trait_focus_data = await get_user_profile_trait_focus_data(user_id)
            smart_event_today= await get_pending_smart_events(user_obj)
            user_kpi = await get_kpi_nps_block(user_id)
            
            last_summary = summaries[0]
            other_summaries = summaries[1:]

            user_timezone = (
                (client_time_context or {}).get("timezone")
                or session_data.get("timezone", "UTC")
            )

            agent = get_starting_agent({
                "session_key": session_key,
                "user_id": user_id,
                "new_user": new_user,
                "new_session": new_session,
                "last_summary": last_summary,
                "user_entities": user_entities,
                "other_summaries": other_summaries,
                "user_full_name": user_full_name,
                "trait_focus_data": trait_focus_data,
                "smart_events": smart_event_today,
                "welcome_history": welcome_history,
                "current_session_history": current_session_history,
                "user_kpi": user_kpi,
                "previous_session_analysis": previous_session_analysis,
                "guardrail_taxonomy": guardrail_taxonomy,
                "user_timezone": user_timezone,
                "current_time_context": client_time_context,
                "previous_session_at": session_data.get("previous_session_at"),
                "created_at": session_data.get('created_at'),
                "conversation_time": session_data.get('conversation_time'),
                "mind_state": session_data.get('mind_state'),
            })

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

            runner = cls._build_realtime_runner(agent)
            context = UserContext(
                user_id=user_id,
                session_id=session_key
            )
            session_context = await runner.run(model_config=model_config, context=context)
            session = await asyncio.wait_for(
                session_context.__aenter__(),
                timeout=REALTIME_CONNECT_TIMEOUT_SECONDS,
            )
            if new_session:
                await asyncio.wait_for(
                    session.send_message("Hi Kaion"),
                    timeout=REALTIME_START_MESSAGE_TIMEOUT_SECONDS,
                )

            return session, session_context, None

        except asyncio.CancelledError:
            await cls._cleanup_realtime_session(session, session_context)
            raise

        except Exception as e:
            await cls._cleanup_realtime_session(session, session_context)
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
            new_user, user_obj = await get_or_create_user(user_id, token)
            session_data = await get_initial_session_data(session_key, user_obj, user_id)

            logger.info(
                "Rebuilding provider session: session_key=%s user_id=%s use_azure=%s",
                session_key, user_id, use_azure,
            )
            user_full_name = ""

            new_session = session_data['created']
            db_session = session_data['session']
            summaries = session_data['summaries']
            user_entities = session_data['entities']
            welcome_history = session_data['welcome_history']
            current_session_history = session_data.get('current_session_history', [])

            trait_focus_data = await get_user_profile_trait_focus_data(user_id)
            # Reconnect: do not stamp events as surfaced (avoid a network blip
            # burning an event's "before"/"after" mention).
            smart_event_today = await get_pending_smart_events(user_obj, mark_surfaced=False)
            user_kpi = await get_kpi_nps_block(user_id)
            previous_session_analysis = await get_recent_topic_memory(
                user_id=user_id,
                current_session_key=session_key,
            )
            guardrail_taxonomy = await get_guardrail_taxonomy()
            

            last_summary = summaries[0]
            other_summaries = summaries[1:]

            agent = get_starting_agent({
                "session_key": session_key,
                "user_id": user_id,
                "new_user": new_user,
                "new_session": new_session,
                "last_summary": last_summary,
                "user_entities": user_entities,
                "other_summaries": other_summaries,
                "user_full_name": user_full_name,
                "trait_focus_data": trait_focus_data,
                "smart_events": smart_event_today,
                "welcome_history": welcome_history,
                "current_session_history": current_session_history,
                "user_kpi": user_kpi,
                "previous_session_analysis": previous_session_analysis,
                "guardrail_taxonomy": guardrail_taxonomy,
                "user_timezone": session_data.get('timezone', 'UTC'),
                "created_at": session_data.get('created_at'),
                "conversation_time": session_data.get('conversation_time'),
                "mind_state": session_data.get('mind_state'),
            })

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

            runner = cls._build_realtime_runner(agent)
            context = UserContext(
                user_id=user_id,
                session_id=session_key
            )
            session_context = await runner.run(
                model_config=model_config,
                context=context
            )
            session = await asyncio.wait_for(
                session_context.__aenter__(),
                timeout=REALTIME_CONNECT_TIMEOUT_SECONDS,
            )

            return session, session_context, None

        except asyncio.CancelledError:
            await cls._cleanup_realtime_session(session, session_context)
            raise

        except Exception as e:
            await cls._cleanup_realtime_session(session, session_context)
            _log_session_start_error(e, session_key, user_id, use_azure=use_azure)
            return None, None, e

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
