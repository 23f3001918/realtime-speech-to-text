from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class TranscriptionCreate(BaseModel):
    text: str = Field(min_length=1)
    title: str | None = Field(default=None, max_length=160)
    language: str | None = Field(default=None, max_length=16)


class TranscriptionUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    text: str | None = Field(default=None, min_length=1)


class TranscriptionRead(BaseModel):
    id: int
    title: str
    text: str
    language: str | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
