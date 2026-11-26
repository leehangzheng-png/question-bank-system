"""SEC-04: image references may never escape the configured upload root."""

from __future__ import annotations

import base64
import io
import os
import zipfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import settings
from app.exceptions import BadRequestError
from app.schemas.question import QuestionCreate, QuestionUpdate
from app.services.exporters.pdf_exporter import PdfExporter
from app.services.exporters.ppt_exporter import PptExporter
from app.services.exporters.word_exporter import WordExporter
from app.services.image_service import ImageService


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.mark.parametrize(
    "reference",
    [
        "../outside.png",
        "q/1/../../outside.png",
        "C:/secret.png",
        "//server/share/secret.png",
        "q\\1\\secret.png",
        "q/1//secret.png",
        "q/1/./secret.png",
        "q/1/secret.png\x00",
        "q/1/secret.png:stream",
        "q/1/CON.png",
        "q/1/trailing.",
    ],
)
def test_question_write_rejects_noncanonical_image_paths(reference: str) -> None:
    with pytest.raises(ValidationError):
        QuestionCreate(
            type=5, subject_id=1, content="question", answer="answer",
            images=[reference],
        )
    with pytest.raises(ValidationError):
        QuestionUpdate(images=[reference])


def test_question_write_preserves_valid_q_reference() -> None:
    reference = "q/1/diagram.png"
    assert QuestionCreate(
        type=5, subject_id=1, content="question", answer="answer",
        images=[reference],
    ).images == [reference]
    assert QuestionUpdate(images=[reference]).images == [reference]


def _row(reference: str) -> dict:
    return {
        "id": 1, "type": 5, "subject_name": "Math", "difficulty": 3,
        "content": "image question", "options": None, "answer": "answer",
        "explanation": None, "tags": [], "images": [reference],
    }


def test_exporters_never_embed_outside_root_image(tmp_path: Path, monkeypatch) -> None:
    upload_root = tmp_path / "uploads"
    upload_root.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    reference = "../outside.png"

    docx = WordExporter(upload_root).export([_row(reference)])
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        assert not any(name.startswith("word/media/") for name in archive.namelist())

    pptx = PptExporter(upload_root).export([_row(reference)])
    with zipfile.ZipFile(io.BytesIO(pptx)) as archive:
        assert not any(name.startswith("ppt/media/") for name in archive.namelist())

    import reportlab.platypus as platypus

    def forbidden_image(*args, **kwargs):
        raise AssertionError("outside image decoder was called")

    monkeypatch.setattr(platypus, "Image", forbidden_image)
    assert PdfExporter(upload_root).export([_row(reference)]).startswith(b"%PDF")


def test_exporters_still_embed_valid_in_root_image(tmp_path: Path, monkeypatch) -> None:
    upload_root = tmp_path / "uploads"
    inside = upload_root / "q" / "1"
    inside.mkdir(parents=True)
    image = inside / "good.png"
    image.write_bytes(PNG)
    row = _row("q/1/good.png")

    docx = WordExporter(upload_root).export([row])
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        assert any(name.startswith("word/media/") for name in archive.namelist())

    pptx = PptExporter(upload_root).export([row])
    with zipfile.ZipFile(io.BytesIO(pptx)) as archive:
        assert any(name.startswith("ppt/media/") for name in archive.namelist())

    import reportlab.platypus as platypus

    original_image = platypus.Image
    opened: list[str] = []

    def recording_image(path, *args, **kwargs):
        opened.append(path)
        return original_image(path, *args, **kwargs)

    monkeypatch.setattr(platypus, "Image", recording_image)
    assert PdfExporter(upload_root).export([row]).startswith(b"%PDF")
    assert opened == [str(image.resolve())]


def test_image_delete_rejects_prefix_lookalike_directory(
    tmp_path: Path, monkeypatch
) -> None:
    upload_root = tmp_path / "uploads"
    outside = tmp_path / "uploads-other"
    upload_root.mkdir()
    outside.mkdir()
    sentinel = outside / "outside.png"
    sentinel.write_bytes(PNG)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))

    with pytest.raises(BadRequestError):
        ImageService().delete("../uploads-other/outside.png")

    assert sentinel.read_bytes() == PNG


def test_exporter_rejects_symlink_escape(tmp_path: Path) -> None:
    upload_root = tmp_path / "uploads"
    inside = upload_root / "q" / "1"
    inside.mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    link = inside / "linked.png"
    try:
        os.symlink(outside, link)
    except OSError as exc:
        pytest.skip(f"symlink privilege unavailable: {exc}")

    docx = WordExporter(upload_root).export([_row("q/1/linked.png")])
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        assert not any(name.startswith("word/media/") for name in archive.namelist())


def test_image_delete_and_cleanup_skip_symlink_escape(tmp_path: Path, monkeypatch) -> None:
    upload_root = tmp_path / "uploads"
    q_root = upload_root / "q"
    q_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.png"
    sentinel.write_bytes(PNG)
    link = q_root / "1"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink privilege unavailable: {exc}")
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(upload_root))
    service = ImageService()

    with pytest.raises(BadRequestError):
        service.delete("q/1/keep.png")
    assert service.cleanup_unreferenced(set()) == 0
    assert service.delete_by_question(1) == 0
    assert sentinel.read_bytes() == PNG
