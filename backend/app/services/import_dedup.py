"""Version-separated, image-aware fingerprints for ordinary file imports."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.models.question import Question
from app.services.asset_paths import existing_image_path
from app.services.parsers.base_parser import ParsedQuestion
from app.services.question_fingerprint import canonical_base_hash, image_fingerprint


_CHUNK_SIZE = 1024 * 1024


def parsed_image_digests(question: ParsedQuestion) -> tuple[str, ...]:
    """Hash every image that will be saved, in its stable array order."""
    return tuple(hashlib.sha256(data).hexdigest() for data in question.images)


def fingerprint_question(question: ParsedQuestion) -> str:
    """Preserve text-only hashes; domain-separate image-bearing imports."""
    try:
        base = canonical_base_hash(question.content, question.type, question.options, question.answer)
    except (ValueError, TypeError):
        # Preview still displays invalid/unknown answers for manual review.
        base = Question.compute_hash(question.content, question.type, question.options, question.answer)
    return image_fingerprint(base, parsed_image_digests(question))


def persisted_image_digests(paths: list[str], upload_root: Path) -> tuple[str, ...] | None:
    """Read only safe complete candidates; unknown evidence cannot prove a duplicate."""
    digests: list[str] = []
    for reference in paths:
        path = existing_image_path(upload_root, reference)
        if path is None:
            return None
        try:
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(_CHUNK_SIZE):
                    digest.update(chunk)
            digests.append(digest.hexdigest())
        except (OSError, ValueError):
            return None
    return tuple(digests)
