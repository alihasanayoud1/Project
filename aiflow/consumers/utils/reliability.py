import base64
import json
import logging
import os
from typing import List, Optional, Tuple

from chatbot.redis_utils import build_redis_url

try:
    from redis import asyncio as aioredis
except Exception:  
    aioredis = None

logger = logging.getLogger(__name__)

class ReliabilityStore:
    def __init__(self) -> None:
        self.enabled = os.getenv("WEBSOCKET_RELIABILITY_ENABLED", "false").lower() == "true"
        self.redis_url = build_redis_url()
        self.queue_ttl_seconds = int(os.getenv("WEBSOCKET_QUEUE_TTL_SECONDS", "600"))
        self.lock_ttl_seconds = int(os.getenv("WEBSOCKET_FINALIZE_LOCK_TTL_SECONDS", "120"))
        self.metrics_ttl_seconds = int(os.getenv("WEBSOCKET_METRICS_TTL_SECONDS", "900"))
        self.max_pending_chunks = int(os.getenv("WEBSOCKET_MAX_PENDING_CHUNKS", "256"))
        self._client = None
    async def next_turn_id(self, session_key: str) -> int:
        redis = await self._client_or_none()
        if redis is None:
            return 0
        key = f"ws:turn_counter:{session_key}"
        val = await redis.incr(key)
        await redis.expire(key, self.metrics_ttl_seconds)
        return int(val) - 1
    
    async def _client_or_none(self):
        if not self.enabled or aioredis is None:
            return None
        if self._client is None:
            self._client = aioredis.from_url(self.redis_url, decode_responses=True)
        return self._client

    @staticmethod
    def _turn_prefix(session_key: str, turn_id: int) -> str:
        return f"ws:turn:{session_key}:{turn_id}"

    async def incr_metric(self, session_key: str, metric: str, count: int = 1) -> None:
        redis = await self._client_or_none()
        if redis is None:
            return
        
        key = f"ws:metrics:{session_key}"
        await redis.hincrby(key, metric, count)
        await redis.expire(key, self.metrics_ttl_seconds)

    async def next_chunk_id(self, session_key: str, turn_id: int) -> int:
        redis = await self._client_or_none()
        if redis is None:
            return 0
        key = f"{self._turn_prefix(session_key, turn_id)}:seq"
        val = await redis.incr(key)
        await redis.expire(key, self.queue_ttl_seconds)
        return int(val)

    async def enqueue_pending_chunk(self, session_key: str, turn_id: int, chunk_id: int, audio_bytes: bytes) -> bool:
        redis = await self._client_or_none()
        if redis is None:
            return False
        key = f"{self._turn_prefix(session_key, turn_id)}:pending"
        payload = json.dumps(
            {"chunk_id": chunk_id, "audio_b64": base64.b64encode(audio_bytes).decode("utf-8")}
        )
        size = await redis.llen(key)
        if size >= self.max_pending_chunks:
            await self.incr_metric(session_key, "chunks_dropped_overflow")
            return False
        await redis.rpush(key, payload)
        await redis.expire(key, self.queue_ttl_seconds)
        await self.incr_metric(session_key, "chunks_queued")
        return True

    async def pop_pending_chunks(self, session_key: str, turn_id: int, limit: int = 64) -> List[Tuple[int, bytes]]:
        redis = await self._client_or_none()
        if redis is None:
            return []
        key = f"{self._turn_prefix(session_key, turn_id)}:pending"
        out: List[Tuple[int, bytes]] = []
        for _ in range(limit):
            item = await redis.lpop(key)
            if item is None:
                break
            try:
                parsed = json.loads(item)
                out.append((int(parsed["chunk_id"]), base64.b64decode(parsed["audio_b64"])))
            except Exception:
                logger.warning("Invalid pending audio payload encountered")
        if out:
            await self.incr_metric(session_key, "chunks_flushed", len(out))
        return out

    async def mark_chunk_sent(self, session_key: str, turn_id: int, chunk_id: int) -> None:
        redis = await self._client_or_none()
        if redis is None:
            return
        key = f"{self._turn_prefix(session_key, turn_id)}:sent"
        await redis.sadd(key, str(chunk_id))
        await redis.expire(key, self.queue_ttl_seconds)
        await self.incr_metric(session_key, "chunks_forwarded")

    async def acquire_finalize_lock(self, session_key: str, turn_id: int, reason: str) -> bool:
        redis = await self._client_or_none()
        if redis is None:
            return True
        key = f"{self._turn_prefix(session_key, turn_id)}:finalize_lock"
        ok = await redis.set(key, reason, ex=self.lock_ttl_seconds, nx=True)
        return bool(ok)

    async def mark_turn_finalized(self, session_key: str, turn_id: int, reason: str) -> bool:
        redis = await self._client_or_none()
        if redis is None:
            return True
        key = f"{self._turn_prefix(session_key, turn_id)}:finalized"
        ok = await redis.set(key, reason, ex=self.queue_ttl_seconds, nx=True)
        if ok:
            await self.incr_metric(session_key, "turns_finalized")
        return bool(ok)

    async def clear_turn_state(self, session_key: str, turn_id: int) -> None:
        redis = await self._client_or_none()
        if redis is None:
            return
        p = self._turn_prefix(session_key, turn_id)
        await redis.delete(f"{p}:pending", f"{p}:sent", f"{p}:seq", f"{p}:finalize_lock")


reliability_store = ReliabilityStore()
