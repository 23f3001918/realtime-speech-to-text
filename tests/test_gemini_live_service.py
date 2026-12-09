import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np


def test_float32_samples_are_converted_to_little_endian_pcm16() -> None:
    from app.service.gemini_live_service import _float32_to_pcm16

    samples = np.array([-1.0, -0.5, 0.0, 0.5, 1.0], dtype=np.float32)

    pcm = _float32_to_pcm16(samples)

    assert pcm == np.array(
        [-32768, -16384, 0, 16383, 32767], dtype="<i2"
    ).tobytes()


def test_transcription_events_include_interim_and_final_text() -> None:
    from app.service.gemini_live_service import _transcription_events

    response = SimpleNamespace(
        server_content=SimpleNamespace(
            interim_input_transcription=SimpleNamespace(text="hello"),
            input_transcription=SimpleNamespace(text="hello there"),
        )
    )

    assert _transcription_events(response) == [
        ("partial", "hello"),
        ("final", "hello there"),
    ]


def test_transcription_events_ignore_responses_without_server_content() -> None:
    from app.service.gemini_live_service import _transcription_events

    assert _transcription_events(SimpleNamespace(server_content=None)) == []


def test_short_recording_waits_for_final_transcript_after_stop(monkeypatch) -> None:
    from app.service import gemini_live_service

    class FakeWebSocket:
        def __init__(self) -> None:
            self.messages = [
                {"type": "websocket.receive", "text": '{"type":"start"}'},
                {
                    "type": "websocket.receive",
                    "bytes": np.array([0.25], dtype="<f4").tobytes(),
                },
                {"type": "websocket.receive", "text": '{"type":"stop"}'},
            ]
            self.sent = []

        async def receive(self):
            return self.messages.pop(0)

        async def send_json(self, message):
            self.sent.append(message)

        async def close(self, code):
            raise AssertionError(f"Unexpected WebSocket close: {code}")

    class FakeSession:
        def __init__(self) -> None:
            self.responses = asyncio.Queue()

        async def send_realtime_input(self, *, audio=None, audio_stream_end=None):
            assert audio is None
            assert audio_stream_end is True
            await self.responses.put(
                SimpleNamespace(
                    server_content=SimpleNamespace(
                        interim_input_transcription=SimpleNamespace(text="hello"),
                        input_transcription=None,
                    )
                )
            )
            await self.responses.put(
                SimpleNamespace(
                    server_content=SimpleNamespace(
                        interim_input_transcription=None,
                        input_transcription=SimpleNamespace(text="hello there"),
                    )
                )
            )

        async def receive(self):
            while True:
                yield await self.responses.get()

    saved = []

    async def skip_sdk_audio_send(session, pcm_audio):
        assert session is not None
        assert len(pcm_audio) == 2

    def save_transcription(db, text, language):
        assert db is not None
        saved.append((text, language))
        return SimpleNamespace(id=12)

    monkeypatch.setattr(gemini_live_service, "_send_audio", skip_sdk_audio_send)
    monkeypatch.setattr(
        gemini_live_service, "SessionLocal", lambda: nullcontext(object())
    )
    monkeypatch.setattr(
        gemini_live_service.transcription_service,
        "save_final_transcription",
        save_transcription,
    )

    websocket = FakeWebSocket()
    asyncio.run(gemini_live_service._serve_session(websocket, FakeSession()))

    assert saved == [("hello there", None)]
    assert websocket.sent[-1] == {
        "type": "final",
        "id": 12,
        "text": "hello there",
        "language": None,
    }
