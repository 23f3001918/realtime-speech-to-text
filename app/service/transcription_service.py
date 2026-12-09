from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Transcription
from app.schemas import TranscriptionCreate, TranscriptionUpdate


class TranscriptionNotFoundError(Exception):
    pass


class InvalidTranscriptionUpdateError(Exception):
    pass


def list_transcriptions(
    db: Session, q: str | None = None, limit: int = 50, offset: int = 0
) -> list[Transcription]:
    statement = select(Transcription)
    search_term = q.strip() if q else ""
    if search_term:
        pattern = f"%{search_term}%"
        statement = statement.where(
            or_(
                Transcription.title.ilike(pattern),
                Transcription.text.ilike(pattern),
            )
        )
    statement = (
        statement.order_by(Transcription.created_at.desc(), Transcription.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(db.scalars(statement))


def create_transcription(
    db: Session, payload: TranscriptionCreate
) -> Transcription:
    record = Transcription(
        title=payload.title or payload.text[:60],
        text=payload.text,
        language=payload.language,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def get_transcription(db: Session, transcription_id: int) -> Transcription:
    record = db.get(Transcription, transcription_id)
    if record is None:
        raise TranscriptionNotFoundError
    return record


def update_transcription(
    db: Session, transcription_id: int, payload: TranscriptionUpdate
) -> Transcription:
    record = get_transcription(db, transcription_id)
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise InvalidTranscriptionUpdateError(
            "Provide a title or text to update"
        )
    if any(value is None for value in changes.values()):
        raise InvalidTranscriptionUpdateError("Title and text cannot be null")
    for field, value in changes.items():
        setattr(record, field, value)
    db.commit()
    db.refresh(record)
    return record


def delete_transcription(db: Session, transcription_id: int) -> None:
    record = get_transcription(db, transcription_id)
    db.delete(record)
    db.commit()


def save_final_transcription(
    db: Session, text: str, language: str | None
) -> Transcription | None:
    if not text:
        return None
    return create_transcription(
        db,
        TranscriptionCreate(text=text, language=language),
    )
