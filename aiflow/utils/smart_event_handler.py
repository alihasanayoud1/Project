import logging

logger = logging.getLogger(__name__)

def handle_send_email(event):
    logger.info(
        f"[EMAIL EVENT] user={event.user_id} payload={event.payload}"
    )
def handle_send_chat_message(event):
    logger.info(
        f"[CHAT MESSAGE EVENT] user={event.user_id} session={event.session_id} payload={event.payload}"
    )
def handle_send_notification(event):
    logger.info(
        f"[NOTIFICATION EVENT] user={event.user_id} payload={event.payload}"
    )


EVENT_HANDLERS = {
    "SEND_EMAIL": handle_send_email,
    "SEND_CHAT_MESSAGE": handle_send_chat_message,
    "SEND_NOTIFICATION": handle_send_notification,
}