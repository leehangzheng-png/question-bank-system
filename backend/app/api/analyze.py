"""AI analysis: detached reads, strict output and durable atomic application."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from app.database import async_session_factory
from app.dependencies import AIIdentity, get_ai_identity
from app.limiter import limiter
from app.schemas.analysis import AnalyzeResult, BatchAnalyzeRequest, BatchAnalyzeResult
from app.schemas.common import ApiResponse
from app.services.analysis_service import AnalysisService
from app.services.tag_suggest_service import TagSuggestService
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)
suggest_service = TagSuggestService()
analysis_service = AnalysisService(suggest_service)


@router.post("/batch", response_model=ApiResponse[BatchAnalyzeResult])
@limiter.limit("5/minute")
async def batch_analyze(
    body: BatchAnalyzeRequest, request: Request,
    current_user: AIIdentity = Depends(get_ai_identity),
):
    """Analyze all requested IDs; applying requires a stable UUID request_id.

    Subject suggestions are informational. Existing subjects are preserved.
    Retry an uncertain application with exactly the same IDs and request_id.
    """
    result = await analysis_service.batch(async_session_factory, current_user, body)
    return ApiResponse.ok(data=result)


@router.post("/{question_id}", response_model=ApiResponse[AnalyzeResult])
@limiter.limit("10/minute")
async def analyze_question(
    request: Request,
    question_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    current_user: AIIdentity = Depends(get_ai_identity),
):
    result = await analysis_service.batch(async_session_factory, current_user,
        BatchAnalyzeRequest(question_ids=[question_id]))
    return ApiResponse.ok(data=result.results[0])
