def build_turn_detection(
    vad_type: str,
    *,
    threshold: float,
    silence_duration_ms: int,
    prefix_padding_ms: int,
    interrupt_response: bool,
    create_response: bool,
) -> dict[str, str | float | int | bool]:
    turn_detection: dict[str, str | float | int | bool] = {
        "type": vad_type,
        "interrupt_response": interrupt_response,
        "create_response": create_response,
    }

    if vad_type == "semantic_vad":
        return turn_detection

    if vad_type == "server_vad":
        turn_detection.update(
            {
                "threshold": threshold,
                "silence_duration_ms": silence_duration_ms,
                "prefix_padding_ms": prefix_padding_ms,
            }
        )
        return turn_detection

    raise ValueError(
        f"Unsupported VAD_TYPE {vad_type!r}; expected 'semantic_vad' or 'server_vad'"
    )
