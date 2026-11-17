import logging

logger = logging.getLogger(__name__)

_RESET_ERRNOS = frozenset({104, 10054, 32, 54})
_TRANSPORT_RESET_EXC_NAMES = frozenset({
    "ConnectionResetError",
    "ConnectionClosedError",
    "IncompleteReadError",
    "OSError",
})

CLIENT_GONE_EXC_NAMES = frozenset({
    "ClientDisconnected",       # uvicorn / ASGI
    "ConnectionClosedError",    # websockets library — no close frame / abrupt drop
    "ConnectionClosedOK",       # websockets library — clean close
    "ProtocolError",            # websockets framing / protocol error (e.g. incorrect masking)
    "StopConsumer",             # Django Channels
    "WebSocketDisconnect",      # Starlette / some ASGI stacks
    "IncompleteReadError",      # asyncio — TCP connection dropped mid-frame
})


def is_client_gone(exc: Exception) -> bool:
    """Return True when the exception means the client socket is already closed."""
    if type(exc).__name__ in CLIENT_GONE_EXC_NAMES:
        return True

    if isinstance(exc, RuntimeError) and "websocket.send" in str(exc):
        return True
    return False

_RESET_SUBSTRINGS = ("no close frame received or sent",)

def is_provider_transport_reset(exc: Exception) -> bool:
    name = type(exc).__name__
    logger.debug("Classifying exception for transport reset: name=%s exc=%s", name, exc)
    if name == "ConnectionClosedOK":
        return False  
    if name in _TRANSPORT_RESET_EXC_NAMES:
        code = getattr(exc, "code", None)
        # 1006 ("Abnormal Closure") is a synthetic code websockets reports
        # precisely for "no close frame received or sent" — i.e. this IS
        # the reset case, not a real negotiated close. Only a genuine
        # close-frame code (1000, 1001, 1008, ...) disqualifies this as
        # a transport reset.
        if name == "ConnectionClosedError" and code is not None and code != 1006:
            return False
        errno = getattr(exc, "errno", None)
        if errno in _RESET_ERRNOS:
            return True
        cause = exc.__cause__
        if cause is not None and getattr(cause, "errno", None) in _RESET_ERRNOS:
            return True

        if name in ("ConnectionResetError", "IncompleteReadError"):
            return True
    text = str(exc).lower()
    if any(s in text for s in _RESET_SUBSTRINGS):
        return True

    cause = getattr(exc, "__cause__", None)
    if cause is not None and any(s in str(cause).lower() for s in _RESET_SUBSTRINGS):
        return True

    return False

def is_session_expiry(exc: Exception) -> bool:
    if getattr(exc, "code", None) == 1001:
        return True

    text = str(exc).lower()
    return "1001" in text or "maximum duration" in text

def _http_status(exc: Exception):
    response = getattr(exc, "response", None)
    if response is None:
        return None
    return getattr(response, "status_code", None) or getattr(response, "status", None)

def is_rate_limited(exc: Exception) -> bool:
    if _http_status(exc) == 429:
        return True
    return "429" in str(exc)
