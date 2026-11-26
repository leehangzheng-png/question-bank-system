"""Validate the complete state before a normal question create/update mutates ORM."""
from __future__ import annotations

from pydantic import ValidationError as ModelValidationError

from app.exceptions import ValidationError
from app.models.question import Question
from app.schemas.question import QuestionCreate, QuestionUpdate


def prepare_question_write(body: QuestionCreate | QuestionUpdate, existing: Question | None = None) -> QuestionCreate:
    values = {} if existing is None else {
        name: getattr(existing, name) for name in (
            'type', 'subject_id', 'difficulty', 'content', 'options', 'answer', 'explanation', 'images')
    }
    if existing is not None:
        values['tag_ids'] = [tag.id for tag in existing.tags]
    values.update(body.model_dump(exclude_unset=existing is not None))
    try:
        return QuestionCreate.model_validate(values)
    except ModelValidationError as exc:
        raise ValidationError('; '.join(error['msg'] for error in exc.errors(include_input=False))) from exc
