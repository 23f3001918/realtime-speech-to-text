from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from app.config import settings


@dataclass(frozen=True)
class SpeechSegment:
    text: str
    start: float
    end: float


@lru_cache(maxsize=1)
def get_model():
    from faster_whisper import WhisperModel

    return WhisperModel(
        settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )


def transcribe_audio(
    audio: np.ndarray, initial_prompt: str | None = None
) -> tuple[str, str | None, list[SpeechSegment]]:
    model = get_model()
    segments, info = model.transcribe(
        audio,
        beam_size=1,
        language=None,
        vad_filter=True,
        initial_prompt=(
            settings.whisper_initial_prompt
            if initial_prompt is None
            else initial_prompt
        ),
    )
    speech_segments = [
        SpeechSegment(
            text=segment.text.strip(),
            start=float(segment.start),
            end=float(segment.end),
        )
        for segment in segments
    ]
    transcript = " ".join(segment.text for segment in speech_segments).strip()
    return transcript, info.language, speech_segments
