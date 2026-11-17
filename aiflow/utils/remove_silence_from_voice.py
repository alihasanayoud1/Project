import numpy as np
import librosa

def remove_silence_from_pcm(pcm_bytes: bytes, sample_rate: int = 16000, top_db: int = 30, min_silence_len_sec: float = 0.2) -> bytes:
    audio_np = np.frombuffer(pcm_bytes, dtype=np.int16)

    intervals = librosa.effects.split(audio_np, top_db=top_db)

    trimmed_audio = []
    min_silence_len_samples = int(min_silence_len_sec * sample_rate)

    for i, (start, end) in enumerate(intervals):
        if i > 0:
            trimmed_audio.append(np.zeros(min_silence_len_samples, dtype=np.int16))
        trimmed_audio.append(audio_np[start:end])

    audio_trimmed = np.concatenate(trimmed_audio)

    return audio_trimmed.tobytes()
