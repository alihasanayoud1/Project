import hashlib
import json
import logging
import os
import time
from typing import Optional, Tuple
from typing import Optional
from urllib.parse import parse_qs
import httpx

try:
    from redis import asyncio as aioredis
    from redis import Redis
    from redis import exceptions as redis_exceptions
except Exception:  
    aioredis = None
    Redis = None
    redis_exceptions = None

from chatbot.redis_utils import build_redis_url

logger = logging.getLogger(__name__)

WS_AUTH_ENABLED = os.getenv("WS_AUTH_ENABLED", "false").lower() == "true"
WS_AUTH_TTL_SECONDS = int(os.getenv("WS_AUTH_TTL_SECONDS", "21600"))
WS_AUTH_NEGATIVE_TTL_SECONDS = int(os.getenv("WS_AUTH_NEGATIVE_TTL_SECONDS", "90"))
WS_AUTH_ME_URL = os.getenv("WS_AUTH_ME_URL", "https://api.kaion.worknomads.com/api/me")
WS_AUTH_TIMEOUT_SECONDS = float(os.getenv("WS_AUTH_TIMEOUT_SECONDS", "2.5"))
WS_AUTH_MAX_RETRIES = int(os.getenv("WS_AUTH_MAX_RETRIES", "1"))
WS_AUTH_ADMIN_TOKEN = os.getenv("WS_AUTH_ADMIN_TOKEN", "")

_ASYNC_REDIS = None
_SYNC_REDIS = None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _cache_key(token: str) -> str:
    return f"cf:auth:ws:token:{_token_hash(token)}"


def _deny_key(token: str) -> str:
    return f"cf:auth:ws:deny:{_token_hash(token)}"


async def _redis_async_client():
    global _ASYNC_REDIS
    if aioredis is None:
        return None
    if _ASYNC_REDIS is None:
        _ASYNC_REDIS = aioredis.from_url(build_redis_url(), decode_responses=True)
    return _ASYNC_REDIS

def _redis_sync_client():
    global _SYNC_REDIS
    if Redis is None:
        return None
    if _SYNC_REDIS is None:
        _SYNC_REDIS = Redis.from_url(build_redis_url(), decode_responses=True)
    return _SYNC_REDIS

def extract_admin_token(authorization_header: str) -> Optional[str]:
    if not authorization_header:
        return None
    parts = authorization_header.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "token":
        return None
    return parts[1].strip() or None



def extract_ws_token_from_scope(scope) -> Optional[str]:
    headers = dict(scope.get("headers", []))
    raw = headers.get(b"authorization", b"").decode("utf-8").strip()

    if raw:
        parts = raw.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() in ["token", "bearer"]:
            return parts[1].strip()

    query_string = scope.get("query_string", b"").decode()
    query_params = parse_qs(query_string)

    token_list = query_params.get("token") or query_params.get("access_token")
    if token_list:
        return token_list[0]

    subprotocols = scope.get("subprotocols", [])
    if len(subprotocols) >= 2 and subprotocols[0] == "token":
        return subprotocols[1]

    return None

async def _fetch_me(token: str) -> Tuple[bool, Optional[dict], Optional[int]]:
    timeout = httpx.Timeout(WS_AUTH_TIMEOUT_SECONDS)
    last_status = None
    logger.info("Start /me API")
    for _ in range(WS_AUTH_MAX_RETRIES + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                resp = await client.get(
                    WS_AUTH_ME_URL,
                    headers={"authorization": f"Token {token}"},
                )

            last_status = resp.status_code
            if resp.status_code == 200:
                payload = resp.json()
                
                if not payload.get("user_id") or not payload.get("email"):
                    return False, None, resp.status_code
                return True, payload, resp.status_code
            if resp.status_code in (401, 403):
                return False, None, resp.status_code
        except Exception as e:
            logger.error(f"fetch me: Error ({type(e).__name__}: {e})", exc_info=True)

        await asyncio_sleep_short()

    return False, None, last_status


async def asyncio_sleep_short():
    import asyncio

    await asyncio.sleep(0.1)


async def authenticate_ws_token(token: str) -> Tuple[bool, Optional[dict], str]:
    if not WS_AUTH_ENABLED:
        return True, None, "ws_auth_disabled"
    if not token:
        return False, None, "missing_token"

    redis = await _redis_async_client()
    key = _cache_key(token)
    deny = _deny_key(token)
    token_hash_prefix = _token_hash(token)[:8]

    if redis is not None:
        try:
            deny_hit = await redis.get(deny)
            if deny_hit:
                return False, None, "invalid_token_cached"

            cached = await redis.get(key)
        except Exception as e:
            logger.warning("Redis read error during WS auth, falling back to upstream: %s", e)
            cached = None

        if cached:
            try:
                user = json.loads(cached)
                # Entries cached before timezone was added are refreshed from /me
                if "timezone" in user:
                    await redis.expire(key, WS_AUTH_TTL_SECONDS)
                    return True, user, "cache_hit"
            except Exception:
                try:
                    await redis.delete(key)
                except Exception:
                    pass

    ok, payload, status_code = await _fetch_me(token)
    if not ok:
        if redis is not None and status_code in (401, 403):
            try:
                await redis.setex(deny, WS_AUTH_NEGATIVE_TTL_SECONDS, str(int(time.time())))
            except Exception as e:
                logger.warning("Redis write error caching deny entry: %s", e)
        logger.info("WS auth failed", extra={"token_hash_prefix": token_hash_prefix, "status_code": status_code})
        return False, None, "upstream_invalid_or_unavailable"

    user_payload = {
        "user_id": str(payload.get("user_id")),
        "full_name": payload.get("full_name") or payload.get("user_name") or "",
        "email": payload.get("email") or "",
        "user_name": payload.get("username") or "",
        "timezone": payload.get("timezone"),
        "utc_offset_minutes": payload.get("utc_offset_minutes"),
    }
    logger.info("===========")
    if redis is not None:
        try:
            await redis.setex(key, WS_AUTH_TTL_SECONDS, json.dumps(user_payload))
        except Exception as e:
            logger.warning("Redis write error caching user payload: %s", e)

    return True, user_payload, "cache_miss_upstream_ok"


def revoke_ws_token_cache(raw_token: str = "", token_hash: str = "") -> str:
    # Callers pass the raw token, or its sha256 when that is all they kept —
    # both address the same cache entries.
    digest = _token_hash(raw_token) if raw_token else (token_hash or "").strip()
    if not digest:
        return "not_found"
    redis = _redis_sync_client()
    if redis is None:
        return "not_found"
    removed = redis.delete(
        f"cf:auth:ws:token:{digest}",
        f"cf:auth:ws:deny:{digest}",
    )
    return "deleted" if removed else "not_found"

def get_user_from_redis(token: str):
    redis = _redis_sync_client()
    if not redis:
        return None

    key = _cache_key(token)
    cached = redis.get(key)

    if not cached:
        return None

    try:
        return json.loads(cached)
    except Exception:
        return None