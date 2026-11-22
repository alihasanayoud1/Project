import math
import os


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def build_realtime_audio_settings() -> dict:
    """Build validated audio input settings shared by all Realtime providers."""
    vad_type = os.getenv("VAD_TYPE", "server_vad").strip().lower()
    noise_reduction = os.getenv(
        "REALTIME_INPUT_NOISE_REDUCTION", "far_field"
    ).strip().lower()
    if noise_reduction not in {"near_field", "far_field"}:
        raise ValueError(
            "REALTIME_INPUT_NOISE_REDUCTION must be near_field or far_field"
        )

    turn_detection = {
        "type": vad_type,
        "create_response": _env_bool("VAD_CREATE_RESPONSE", True),
        "interrupt_response": _env_bool("VAD_INTERRUPT_RESPONSE", True),
    }
    if vad_type == "server_vad":
        threshold = _env_float("VAD_THRESHOLD", 0.75)
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("VAD_THRESHOLD must be between 0 and 1")

        silence_duration_ms = _env_int("VAD_SILENCE_DURATION_MS", 1500)
        prefix_padding_ms = _env_int("VAD_PREFIX_PADDING_MS", 300)
        if silence_duration_ms < 0 or prefix_padding_ms < 0:
            raise ValueError("VAD durations must not be negative")

        turn_detection.update(
            {
                "threshold": threshold,
                "silence_duration_ms": silence_duration_ms,
                "prefix_padding_ms": prefix_padding_ms,
            }
        )
    elif vad_type == "semantic_vad":
        eagerness = os.getenv("VAD_EAGERNESS", "low").strip().lower()
        if eagerness not in {"low", "medium", "high", "auto"}:
            raise ValueError(
                "VAD_EAGERNESS must be low, medium, high, or auto"
            )
        turn_detection["eagerness"] = eagerness
    else:
        raise ValueError("VAD_TYPE must be server_vad or semantic_vad")

    return {
        "input_audio_noise_reduction": {"type": noise_reduction},
        "turn_detection": turn_detection,
    }
