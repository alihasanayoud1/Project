from aiflow.models import History, UserSession
from aiflow.core.database.topics import save_session_topics_sync

import logging
logger = logging.getLogger(__name__)


def _fetch_history_sync(session_key: str):
    """Sync history load for HTTP/on-demand analyze (avoid asyncio.run under ASGI)."""
    try:
        session_obj = UserSession.objects.get(session_key=session_key)
    except UserSession.DoesNotExist:
        return []

    histories = (
        History.objects.filter(session=session_obj, is_harmful=False)
        .order_by("created_at")
    )
    return [
        {
            "user_text": h.user_text,
            "assistant_text": h.assistant_text,
            "agent_name": h.agent_name,
            "is_harmful": h.is_harmful,
            "user_audio_length": h.user_audio_length,
            "created_at": h.created_at.isoformat() if h.created_at else None,
        }
        for h in histories
    ]


def analyze_single_session(session_id: str):
    # Imported here because the classification manager imports aiflow.utils,
    # and this module runs during that package's own import.
    from aiflow.core.managers.classification import (
        build_classification_text,
        classify_conversation,
    )

    try:
        session = UserSession.objects.get(session_key=session_id)
    except UserSession.DoesNotExist:
        return {"status": "error", "message": "Session not found"}

    if session.session_analyze and session.session_analyze != {}:
        return {"status": "success", "data": session.session_analyze}

    try:
        messages = _fetch_history_sync(session.session_key)

        if not messages or len(messages) < 2 or not build_classification_text(messages).strip():
            return {
                "status": "rejected",
                "message": "Conversation is not sufficient for analysis"
            }

        analysis_result, classification = classify_conversation("", messages)

        session.session_analyze = analysis_result
        session.save(update_fields=["session_analyze"])

        if classification is not None:
            save_session_topics_sync(session.session_key, classification)

        return {"status": "success", "data": analysis_result}

    except Exception as e:
        # Boundary for an API view: never surface a traceback to the caller.
        logger.exception("[analyze_single_session ERROR] session_id=%s", session_id)
        return {"status": "error", "message": str(e)}
