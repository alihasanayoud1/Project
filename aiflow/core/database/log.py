from aiflow.models import Log, UserSession
import logging
logger = logging.getLogger(__name__)

def create_log(session_key: str = None, input_data=None, output_data=None,
               log_type: str = "External", name: str = "Log"):
    try:
        session = None

        if session_key:
            session = UserSession.objects.filter(session_key=session_key).first()
            logger.info(f"Warning: Session with key {session_key} does not exist.") if not session else None

        log_entry = Log.objects.create(
            history=None,
            session=session,  
            input_data=input_data,
            log_type=log_type,
            name=name,
            value=output_data
        )

        return log_entry

    except Exception as e:
        logger.warning(f"[create_log] Error creating log: {str(e)}")
        return None