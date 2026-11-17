# aiflow/consumers/not_found.py

from channels.generic.websocket import AsyncWebsocketConsumer
from aiflow.core.database import create_log
from asgiref.sync import sync_to_async
import json

import logging
logger = logging.getLogger(__name__)
class NotFoundConsumer(AsyncWebsocketConsumer):
    session_key = None
    async def send_error_event(
        self,
        message,
        code="internal_error",
        details=None,
        fatal=False
    ):

        payload = {
            "type": "error",
            "code": code,
            "message": message,
            "fatal": fatal,
        }

        if details:
            payload["details"] = details

        try:

            await sync_to_async(create_log)(
                session_key=self.session_key,
                input_data=payload,
                output_data=None,
                log_type="Realtime",
                name="Log"
            )

            await self.send(text_data=json.dumps(payload))

        except Exception as e:
            logger.error(f"❌ Error: {e}")

            fallback_payload = {
                "type": "error",
                "code": "logging_failed",
                "message": str(e),
                "original_payload": payload
            }

            await self.send(text_data=json.dumps(fallback_payload))

    async def connect(self):
        await self.accept()
        await self.send_error_event(
            message="WebSocket route not found",
            code="route_not_found",
            details={
                "path": self.scope.get("path")
            },
            fatal=True
        )

        await self.close(code=4040)