"""Explicit PDF budgets and bounded, private result manifests."""
import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


BUDGET_FIELDS = (
    'IMAGE_MAX_FRAME_PIXELS', 'IMAGE_MAX_FRAMES', 'IMAGE_MAX_TOTAL_PIXELS',
    'MAX_UPLOAD_SIZE_MB', 'SMART_DOC_MAX_UPLOAD_MB', 'SMART_DOC_MAX_PAGES',
    'SMART_DOC_MAX_IMAGES', 'SMART_DOC_SESSION_MAX_MB', 'SMART_DOC_OCR_MAX_PAGES',
    'SMART_DOC_OCR_PAGE_PIXELS', 'SMART_DOC_OCR_TOTAL_PIXELS',
    'SMART_DOC_OCR_MAX_REGIONS', 'SMART_DOC_OCR_TIMEOUT_SECONDS',
)
MANIFEST_BYTES = 4 * 1024**2


class Message(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)


class PdfLimits(Message):
    memory_bytes: int = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    budget_settings: dict[str, int]
    math_model_root: str | None = Field(default=None, max_length=4096)

    @field_validator('budget_settings')
    @classmethod
    def explicit_settings(cls, value):
        if set(value) != set(BUDGET_FIELDS) or any(item <= 0 for item in value.values()):
            raise ValueError('PDF budget settings must match the explicit allowlist')
        return value

    @classmethod
    def from_settings(cls, config):
        from app.services.math_ocr import resolve_model_root
        return cls(memory_bytes=config.PDF_PARSE_MEMORY_MB * 1024**2,
                   timeout_seconds=float(config.PDF_PARSE_TIMEOUT_SECONDS),
                   budget_settings={name: getattr(config, name) for name in BUDGET_FIELDS},
                   math_model_root=resolve_model_root(config) if config.MATH_OCR_ENABLED else None)


class PdfReady(Message):
    type: Literal['ready']
    pid: int = Field(gt=0)
    created_identity: str = Field(min_length=1, max_length=256)
    token: str = Field(pattern=r'^[a-f0-9]{32}$')


class PdfManifest(Message):
    state: Literal['ok', 'error']
    text: str = ''
    image_count: int = Field(default=0, ge=0, le=100)
    metadata: dict[str, Any] = Field(default_factory=dict)
    status_code: Literal[400, 413, 422] = 400
    message: str = Field(default='', max_length=500)


class SourceRegion(Message):
    image_index: int = Field(ge=0, lt=100)
    page: int = Field(gt=0)
    kind: Literal['vector', 'question', 'explanation', 'answer_table']
    number: int | None = Field(default=None, gt=0)
    bbox: list[float] = Field(min_length=4, max_length=4)

    @field_validator('bbox')
    @classmethod
    def valid_rectangle(cls, value):
        if not all(math.isfinite(item) for item in value) or value[0] >= value[2] or value[1] >= value[3]:
            raise ValueError('Invalid source rectangle')
        return value


class NativeMetadata(Message):
    method: Literal['native_pdf']
    vector_image_count: int = Field(ge=0, le=100)
    source_regions: list[SourceRegion] = Field(max_length=100)
    warnings: list[str] = Field(max_length=100)
    astral_repaired_count: int = Field(default=0, ge=0, le=1_000_000)


class MathOcrMetadata(Message):
    engine: Literal['pix2text-1.1.7-mfr-1.5']
    formula_count: int = Field(ge=0, le=100_000)
    formula_fallback_count: int = Field(ge=0, le=100_000)

    @field_validator('formula_fallback_count')
    @classmethod
    def bounded_fallbacks(cls, value, info):
        if value > info.data.get('formula_count', 0):
            raise ValueError('Invalid formula counts')
        return value


class OcrMetadata(Message):
    method: Literal['local_ocr']
    page_count: int = Field(gt=0)
    question_count: int = Field(gt=0, le=100)
    source_regions: list[SourceRegion] = Field(max_length=100)
    required_image_indices: list[int] = Field(max_length=100)
    warnings: list[str] = Field(max_length=100)
    review_required: Literal[True]
    question_image_indices: dict[str, list[int]]
    question_types: dict[str, int]
    math_ocr: MathOcrMetadata | None = None


def validate_metadata(value, image_count, budgets):
    """Validate native output before parent staging or fidelity code uses it."""
    metadata_type = NativeMetadata if value.get('method') == 'native_pdf' else OcrMetadata
    metadata = metadata_type.model_validate(value)
    indices = [region.image_index for region in metadata.source_regions]
    if (len(set(indices)) != len(indices) or any(index >= image_count for index in indices)
            or any(region.page > budgets['SMART_DOC_MAX_PAGES'] for region in metadata.source_regions)):
        raise ValueError('Invalid source region index')
    if isinstance(metadata, NativeMetadata):
        if metadata.vector_image_count != len(indices) or any(
                region.kind != 'vector' or region.number is not None for region in metadata.source_regions):
            raise ValueError('Invalid vector source metadata')
    else:
        keys = set(metadata.question_image_indices)
        if (metadata.page_count > budgets['SMART_DOC_OCR_MAX_PAGES']
                or metadata.question_count != len(keys) or keys != set(metadata.question_types)
                or any(not key.isascii() or not key.isdigit() or int(key) <= 0 for key in keys)
                or metadata.required_image_indices != list(range(image_count))
                or sorted(indices) != list(range(image_count))
                or any(region.page > metadata.page_count or region.kind == 'vector'
                       or (region.kind == 'answer_table') != (region.number is None)
                       or (region.number is not None and str(region.number) not in keys)
                       for region in metadata.source_regions)
                or any(kind not in range(1, 6) for kind in metadata.question_types.values())
                or any(not items or len(items) > image_count or len(items) != len(set(items))
                       or any(index < 0 or index >= image_count for index in items)
                       for items in metadata.question_image_indices.values())):
            raise ValueError('Invalid OCR source metadata')
    return value
