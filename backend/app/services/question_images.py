"""Filesystem checks for the final image state of a normal question write."""
from __future__ import annotations

from app.config import settings
from app.exceptions import ValidationError
from app.schemas.question import QuestionCreate
from app.services.asset_paths import existing_image_path
from app.services.question_image_fields import answer_source_text
from app.services.image_references import image_references_error


def validate_question_images(question: QuestionCreate) -> None:
    """Run in a thread before ORM changes; do not discard missing references."""
    for index, reference in enumerate(question.images or []):
        if existing_image_path(settings.upload_dir_path, reference) is None:
            raise ValidationError(f'图片[{index}]不存在或无法安全访问，请重新上传或修正引用')

    image_count = len(question.images or [])
    fields = [('题干', question.content), ('解析', question.explanation or '')]
    fields.append(('答案', answer_source_text(question.answer)))
    fields.extend((f'选项[{index}]', text) for index, text in enumerate(question.options or []))
    validate_image_references(fields, image_count)


def validate_image_references(fields: list[tuple[str, str]], image_count: int) -> None:
    """Validate raw source slots too, before imported images have file paths."""
    error = image_references_error(fields, image_count)
    if error: raise ValidationError(error)
