import asyncio
import json
import logging
from collections import deque
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, get_db
from app.models import Transcription
from app.schemas import TranscriptionCreate, TranscriptionRead, TranscriptionUpdate
from app.service import gemini_live_service, speech_service, transcription_service


router = APIRouter()
logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parents[1] / "static"
SAMPLE_RATE = 16_000
PARTIAL_INTERVAL_SECONDS = 3
MAX_RECORDING_SECONDS = 30 * 60
MAX_UNCOMMITTED_SECONDS = 20
RETAIN_CONTEXT_SECONDS = 5


def _join_transcript_text(*parts: str) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip())


def _discard_audio_prefix(
    audio_chunks: deque[np.ndarray], samples_to_discard: int
) -> int:
    remaining = samples_to_discard
    while remaining > 0 and audio_chunks:
        first_chunk = audio_chunks[0]
        if first_chunk.size <= remaining:
            remaining -= first_chunk.size
            audio_chunks.popleft()
        else:
            audio_chunks[0] = first_chunk[remaining:].copy()
            remaining = 0
    return samples_to_discard - remaining


@router.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/api/health", response_model=None)
def health(db: Session = Depends(get_db)) -> dict[str, str] | JSONResponse:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Database health check failed")
        return JSONResponse(
            status_code=503,
            content={"status": "error", "database": "unavailable"},
        )
    return {"status": "ok", "database": "connected"}


@router.get("/api/transcriptions", response_model=list[TranscriptionRead])
def list_transcriptions(
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[Transcription]:
    return transcription_service.list_transcriptions(db, q, limit, offset)


@router.post(
    "/api/transcriptions",
    response_model=TranscriptionRead,
    status_code=201,
)
def create_transcription(
    payload: TranscriptionCreate, db: Session = Depends(get_db)
) -> Transcription:
    return transcription_service.create_transcription(db, payload)


@router.get("/api/transcriptions/{transcription_id}", response_model=TranscriptionRead)
def get_transcription(
    transcription_id: int, db: Session = Depends(get_db)
) -> Transcription:
    try:
        return transcription_service.get_transcription(db, transcription_id)
    except transcription_service.TranscriptionNotFoundError as error:
        raise HTTPException(status_code=404, detail="Transcription not found") from error


@router.put("/api/transcriptions/{transcription_id}", response_model=TranscriptionRead)
def update_transcription(
    transcription_id: int,
    payload: TranscriptionUpdate,
    db: Session = Depends(get_db),
) -> Transcription:
    try:
        return transcription_service.update_transcription(
            db, transcription_id, payload
        )
    except transcription_service.TranscriptionNotFoundError as error:
        raise HTTPException(status_code=404, detail="Transcription not found") from error
    except transcription_service.InvalidTranscriptionUpdateError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.delete("/api/transcriptions/{transcription_id}", status_code=204)
def delete_transcription(transcription_id: int, db: Session = Depends(get_db)) -> None:
    try:
        transcription_service.delete_transcription(db, transcription_id)
    except transcription_service.TranscriptionNotFoundError as error:
        raise HTTPException(status_code=404, detail="Transcription not found") from error


@router.websocket("/ws/transcribe")
async def transcribe_stream(websocket: WebSocket) -> None:
    if settings.stt_provider == "gemini":
        await gemini_live_service.transcribe_stream(websocket)
        return

    await websocket.accept()
    started = False
    sample_count = 0
    audio_chunks: deque[np.ndarray] = deque()
    buffer_sample_count = 0
    samples_since_partial = 0
    committed_text = ""
    language: str | None = None

    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return

            if message.get("text") is not None:
                control = json.loads(message["text"])
                if control.get("type") == "start" and not started:
                    started = True
                    await websocket.send_json({"type": "ready"})
                    continue
                if control.get("type") == "stop" and started:
                    break
                await websocket.send_json(
                    {"type": "error", "message": "Unexpected recording control message"}
                )
                continue

            chunk = message.get("bytes")
            if chunk is None:
                continue
            if not started:
                await websocket.send_json(
                    {"type": "error", "message": "Send a start message before audio"}
                )
                await websocket.close(code=1008)
                return

            samples = np.frombuffer(chunk, dtype=np.float32).copy()
            if samples.size == 0:
                continue
            sample_count += samples.size
            if sample_count > SAMPLE_RATE * MAX_RECORDING_SECONDS:
                await websocket.send_json(
                    {"type": "error", "message": "Recording limit is 30 minutes"}
                )
                await websocket.close(code=1009)
                return
            audio_chunks.append(samples)
            buffer_sample_count += samples.size
            samples_since_partial += samples.size

            if (
                samples_since_partial >= SAMPLE_RATE * PARTIAL_INTERVAL_SECONDS
            ):
                audio = np.concatenate(tuple(audio_chunks))
                draft, language, segments = await asyncio.to_thread(
                    speech_service.transcribe_audio, audio
                )
                buffer_duration = buffer_sample_count / SAMPLE_RATE
                if buffer_duration > MAX_UNCOMMITTED_SECONDS:
                    commit_cutoff = buffer_duration - RETAIN_CONTEXT_SECONDS
                    committed_segments = []
                    for segment in segments:
                        if segment.end >= commit_cutoff:
                            break
                        committed_segments.append(segment)

                    if committed_segments:
                        committed_text = _join_transcript_text(
                            committed_text,
                            *(segment.text for segment in committed_segments),
                        )
                        last_committed_end = committed_segments[-1].end
                        samples_to_discard = min(
                            buffer_sample_count,
                            int(last_committed_end * SAMPLE_RATE),
                        )
                        discarded_samples = _discard_audio_prefix(
                            audio_chunks, samples_to_discard
                        )
                        buffer_sample_count -= discarded_samples
                        draft = " ".join(
                            segment.text for segment in segments[len(committed_segments) :]
                        ).strip()

                await websocket.send_json(
                    {
                        "type": "partial",
                        "text": _join_transcript_text(committed_text, draft),
                        "language": language,
                    }
                )
                samples_since_partial = 0
    except WebSocketDisconnect:
        return

    if not started or sample_count == 0:
        await websocket.send_json(
            {"type": "error", "message": "No audio was received"}
        )
        return

    remaining_text = ""
    if buffer_sample_count:
        audio = np.concatenate(tuple(audio_chunks))
        remaining_text, language, _ = await asyncio.to_thread(
            speech_service.transcribe_audio, audio
        )
    final_text = _join_transcript_text(committed_text, remaining_text)
    with SessionLocal() as db:
        record = transcription_service.save_final_transcription(
            db, final_text, language
        )

    await websocket.send_json(
        {
            "type": "final",
            "id": record.id if record is not None else None,
            "text": final_text,
            "language": language,
        }
    )
