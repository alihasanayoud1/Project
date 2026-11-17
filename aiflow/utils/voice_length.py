def get_pcm_duration(pcm_data, sample_rate: int = 16000) -> float:
    if not pcm_data:
        return 0.0

    if isinstance(pcm_data, list):
        pcm_data = b"".join(pcm_data)

    num_samples = len(pcm_data) // 2
    duration_seconds = num_samples / sample_rate
    return duration_seconds
