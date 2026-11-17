import logging

from agents import RunContextWrapper, function_tool
from channels.db import database_sync_to_async

logger = logging.getLogger(__name__)


@database_sync_to_async
def _save_kpi_feedback(user_id, session_key, kpi_dimension, agreement, feedback, requested_change):
    from aiflow.models import KpiFeedback, KpiResult, UserSession

    session = UserSession.objects.get(session_key=session_key, user_id=user_id)
    latest_kpi = KpiResult.objects.filter(user_id=user_id).first()
    record = KpiFeedback.objects.create(
        user_id=user_id,
        session=session,
        kpi_result=latest_kpi,
        kpi_dimension=kpi_dimension,
        agreement=agreement,
        feedback=feedback,
        requested_change=requested_change,
    )
    if latest_kpi is not None:
        _mirror_to_user_data(user_id, session, latest_kpi, kpi_dimension, agreement, feedback, requested_change)
    return record.id


def _mirror_to_user_data(user_id, session, kpi, kpi_dimension, agreement, feedback, requested_change):
    # Also log it on the unified UserData feedback so the admin sees all of a
    # user's feedback in one place. KpiFeedback stays the primary record.
    from aiflow.core.database.user_data import record_feedback, sync_kpi_result
    from aiflow.models import UserData, UserDataFeedbackChannel, UserDataType

    try:
        sync_kpi_result(kpi)
        row = UserData.objects.get(
            user_id=user_id, data_type=UserDataType.KPI_RESULT, key=kpi.calculation_date.isoformat()
        )
        record_feedback(
            user_id,
            row.pk,
            agreement,
            comment=feedback,
            aspect=kpi_dimension,
            suggested_value=requested_change or None,
            session=session,
            channel=UserDataFeedbackChannel.KPI_FEEDBACK_TOOL,
        )
    except Exception:
        logger.exception("Failed to mirror KPI feedback to UserData (user_id=%s)", user_id)


@function_tool
async def record_kpi_feedback(
    ctx: RunContextWrapper,
    kpi_dimension: str,
    agreement: str,
    feedback: str,
    requested_change: str = "",
) -> dict:
    """Persist the user's response to the KPI discussion for this session."""
    feedback = feedback.strip()
    agreement = agreement.strip().lower()
    if not feedback:
        return {"status": "not_saved", "reason": "feedback_required"}
    if agreement not in {"agree", "partially_agree", "disagree", "unsure"}:
        return {"status": "not_saved", "reason": "invalid_agreement_value"}

    user_id = ctx.context.user_id
    session_key = ctx.context.session_id
    try:
        feedback_id = await _save_kpi_feedback(
            user_id,
            session_key,
            kpi_dimension.strip(),
            agreement,
            feedback,
            requested_change.strip(),
        )
    except Exception:
        logger.exception("Failed to save KPI feedback (user_id=%s, session_id=%s)", user_id, session_key)
        return {"status": "not_saved", "reason": "storage_error"}

    return {"status": "saved", "feedback_id": feedback_id}