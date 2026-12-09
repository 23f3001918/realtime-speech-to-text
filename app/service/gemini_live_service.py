import asyncio
import json
import logging
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Any, Protocol

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app.config import settings
from app.database import SessionLocal
from app.service import transcription_service

SAMPLE_RATE = 16_000
PCM_CHUNK_SAMPLES = 1_600
MAX_RECORDING_SECONDS = 30 * 60
FINALIZATION_TIMEOUT_SECONDS = 3

logger = logging.getLogger(__name__)


class LiveSession(Protocol):
    async def send_realtime_input(
        self, *, audio: object | None = None, audio_stream_end: bool | None = None
    ) -> None: ...

    def receive(self) -> AsyncIterator[object]: ...


@lru_cache(maxsize=1)
def _get_client() -> Any:
    from google import genai

    return genai.Client(
        api_key=settings.gemini_api_key,
        http_options={"api_version": "v1beta"},
    )


def _float32_to_pcm16(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    scaled = np.where(clipped < 0, clipped * 32768.0, clipped * 32767.0)
    return np.clip(scaled, -32768, 32767).astype("<i2").tobytes()


def _transcription_events(response: object) -> list[tuple[str, str]]:
    server_content = getattr(response, "server_content", None)
    if server_content is None:
        return []

    events: list[tuple[str, str]] = []
    interim = getattr(server_content, "interim_input_transcription", None)
    if interim is not None:
        events.append(("partial", getattr(interim, "text", None) or ""))

    finalized = getattr(server_content, "input_transcription", None)
    if finalized is not None:
        events.append(("final", getattr(finalized, "text", None) or ""))
    return events


def _join_text(*parts: str) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip())


async def _read_transcriptions(
    session: LiveSession, updates: asyncio.Queue[tuple[str, str]]
) -> None:
    while True:
        async for response in session.receive():
            for event in _transcription_events(response):
                await updates.put(event)


async def _wait_for_update(
    updates: asyncio.Queue[tuple[str, str]],
    reader_task: asyncio.Task[None],
    timeout: float,
) -> tuple[str, str] | None:
    update_task = asyncio.create_task(updates.get())
    done, _ = await asyncio.wait(
        {update_task, reader_task},
        timeout=timeout,
        return_when=asyncio.FIRST_COMPLETED,
    )
    if update_task in done:
        return update_task.result()

    update_task.cancel()
    try:
        await update_task
    except asyncio.CancelledError:
        pass

    if reader_task in done:
        error = reader_task.exception()
        if error is not None:
            raise error
    return None


async def _send_transcription_update(
    websocket: WebSocket,
    event: tuple[str, str],
    committed_text: str,
    interim_text: str,
) -> tuple[str, str, bool, bool]:
    kind, text = event
    if kind == "partial":
        interim_text = text
        pending_final = True
        received_final = False
    else:
        committed_text = _join_text(committed_text, text)
        interim_text = ""
        pending_final = False
        received_final = True

    await websocket.send_json(
        {
            "type": "partial",
            "text": _join_text(committed_text, interim_text),
            "language": None,
        }
    )
    return committed_text, interim_text, pending_final, received_final


async def _serve_session(websocket: WebSocket, session: LiveSession) -> None:
    updates: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
    reader_task = asyncio.create_task(_read_transcriptions(session, updates))
    browser_task = asyncio.create_task(websocket.receive())
    update_task = asyncio.create_task(updates.get())

    started = False
    sample_count = 0
    pending_audio = np.empty(0, dtype=np.float32)
    committed_text = ""
    interim_text = ""
    pending_final = False
    received_final = False

    try:
        while True:
            done, _ = await asyncio.wait(
                {browser_task, update_task, reader_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            if reader_task in done:
                error = reader_task.exception()
                if error is not None:
                    raise error
                await websocket.send_json(
                    {"type": "error", "message": "Gemini transcription stream closed"}
                )
                return

            if update_task in done:
                committed_text, interim_text, pending_final, update_received_final = (
                    await _send_transcription_update(
                        websocket,
                        update_task.result(),
                        committed_text,
                        interim_text,
                    )
                )
                received_final = received_final or update_received_final
                update_task = asyncio.create_task(updates.get())

            if browser_task in done:
                message = browser_task.result()
                if message["type"] == "websocket.disconnect":
                    return

                control_text = message.get("text")
                if control_text is not None:
                    try:
                        control = json.loads(control_text)
                    except json.JSONDecodeError:
                        await websocket.send_json(
                            {"type": "error", "message": "Invalid recording control message"}
                        )
                        browser_task = asyncio.create_task(websocket.receive())
                        continue

                    if control.get("type") == "start" and not started:
                        started = True
                        await websocket.send_json({"type": "ready"})
                    elif control.get("type") == "stop" and started:
                        break
                    else:
                        await websocket.send_json(
                            {
                                "type": "error",
                                "message": "Unexpected recording control message",
                            }
                        )
                    browser_task = asyncio.create_task(websocket.receive())
                    continue

                audio_data = message.get("bytes")
                if audio_data is None:
                    browser_task = asyncio.create_task(websocket.receive())
                    continue
                if not started:
                    await websocket.send_json(
                        {"type": "error", "message": "Send a start message before audio"}
                    )
                    await websocket.close(code=1008)
                    return
                if len(audio_data) % 4:
                    await websocket.send_json(
                        {"type": "error", "message": "Audio frame must contain Float32 samples"}
                    )
                    await websocket.close(code=1003)
                    return

                samples = np.frombuffer(audio_data, dtype="<f4")
                sample_count += samples.size
                if sample_count > SAMPLE_RATE * MAX_RECORDING_SECONDS:
                    await websocket.send_json(
                        {"type": "error", "message": "Recording limit is 30 minutes"}
                    )
                    await websocket.close(code=1009)
                    return

                pending_audio = np.concatenate((pending_audio, samples))
                while pending_audio.size >= PCM_CHUNK_SAMPLES:
                    pcm_chunk = _float32_to_pcm16(pending_audio[:PCM_CHUNK_SAMPLES])
                    await _send_audio(session, pcm_chunk)
                    pending_audio = pending_audio[PCM_CHUNK_SAMPLES:]

                browser_task = asyncio.create_task(websocket.receive())

        if not started or sample_count == 0:
            await websocket.send_json(
                {"type": "error", "message": "No audio was received"}
            )
            return

        if pending_audio.size:
            await _send_audio(session, _float32_to_pcm16(pending_audio))
        await session.send_realtime_input(audio_stream_end=True)

        update_task.cancel()
        try:
            await update_task
        except asyncio.CancelledError:
            pass

        while not updates.empty():
            committed_text, interim_text, pending_final, update_received_final = (
                await _send_transcription_update(
                    websocket,
                    updates.get_nowait(),
                    committed_text,
                    interim_text,
                )
            )
            received_final = received_final or update_received_final

        if pending_final or not received_final:
            deadline = asyncio.get_running_loop().time() + FINALIZATION_TIMEOUT_SECONDS
            while pending_final or not received_final:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                event = await _wait_for_update(updates, reader_task, remaining)
                if event is None:
                    break
                committed_text, interim_text, pending_final, update_received_final = (
                    await _send_transcription_update(
                        websocket,
                        event,
                        committed_text,
                        interim_text,
                    )
                )
                received_final = received_final or update_received_final

        if pending_final:
            logger.warning("Gemini did not finalize the last transcription before timeout")
            await websocket.send_json(
                {
                    "type": "error",
                    "message": "Gemini did not finish transcribing the last speech segment",
                }
            )
            return

        final_text = _join_text(committed_text)
        with SessionLocal() as db:
            record = transcription_service.save_final_transcription(
                db, final_text, language=None
            )

        await websocket.send_json(
            {
                "type": "final",
                "id": record.id if record is not None else None,
                "text": final_text,
                "language": None,
            }
        )
    finally:
        for task in (browser_task, update_task):
            if not task.done():
                task.cancel()
        if not reader_task.done():
            reader_task.cancel()
        try:
            await reader_task
        except asyncio.CancelledError:
            pass


async def _send_audio(session: LiveSession, pcm_audio: bytes) -> None:
    from google.genai import types

    await session.send_realtime_input(
        audio=types.Blob(data=pcm_audio, mime_type="audio/pcm;rate=16000")
    )


async def transcribe_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    if not settings.gemini_api_key:
        await websocket.send_json(
            {
                "type": "error",
                "message": "GEMINI_API_KEY is required when STT_PROVIDER=gemini",
            }
        )
        await websocket.close(code=1011)
        return

    from google.genai import errors, types

    config = types.LiveConnectConfig(
        response_modalities=["TEXT"],
        input_audio_transcription=types.AudioTranscriptionConfig(language_codes=[]),
    )
    try:
        async with _get_client().aio.live.connect(
            model=settings.gemini_model,
            config=config,
        ) as session:
            await _serve_session(websocket, session)
    except WebSocketDisconnect:
        return
    except errors.APIError:
        logger.exception("Gemini Live transcription failed")
        if websocket.application_state == WebSocketState.CONNECTED:
            await websocket.send_json(
                {"type": "error", "message": "Gemini transcription service failed"}
            )
            await websocket.close(code=1011)
