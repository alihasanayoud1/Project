import time
import asyncio
import logging

logger = logging.getLogger(__name__)

async def monitor_session_time(session, prompt: str, interval: int):
    try:
        start_time = time.monotonic()
        last_block = -1

        await asyncio.sleep(interval)
        while True:
            if not session.session:
                break

            elapsed = int(time.monotonic() - start_time)
            current_block = elapsed // interval

            if current_block > last_block:
                last_block = current_block
                if session.session:
                    logger.info(f"-- send activity for Agent at {elapsed}s --")
                    await session.session.send_message(prompt)

            await asyncio.sleep(1)

    except asyncio.CancelledError:
        pass