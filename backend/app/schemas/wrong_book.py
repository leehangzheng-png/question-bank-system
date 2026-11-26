"""Wrong-book response contracts."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class WrongBookItemView(BaseModel):
    id: int
    question_id: int
    content: str
    options: list[str] | None = None
    images: list[str] | None = None
    type: int
    difficulty: int
    subject_id: int
    subject_name: str | None = None
    answer: Any = None
    explanation: str | None = None
    collected_at: datetime


class WrongBookAddResult(BaseModel):
    question_id: int
    created: bool
