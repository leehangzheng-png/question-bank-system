"""AI 解题 API — 为指定题目生成详细解答。"""

from typing import Annotated
from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel
from app.database import async_session_factory
from app.limiter import limiter
from app.exceptions import NotFoundError, BadRequestError
from app.dependencies import AIIdentity, get_ai_identity
from app.repositories.question_repo import QuestionRepo
from app.schemas.common import ApiResponse
from app.services.solve_service import SolveService
from app.api.route_commit import CommitRoute

router = APIRouter(route_class=CommitRoute)
solve_service = SolveService()
question_repo = QuestionRepo()


class SolveResponse(BaseModel):
    """AI 解题响应。"""
    question_id: int
    solution: str  # Markdown 格式的解答（含 KaTeX 标记）


@router.post("/{question_id}", response_model=ApiResponse[SolveResponse])
@limiter.limit("10/minute")
async def solve_question(
    request: Request,
    question_id: Annotated[int, Path(gt=0, le=9223372036854775807)],
    current_user: AIIdentity = Depends(get_ai_identity),
):
    """AI 解题：调用 LLM 为指定题目生成详细的分步解答。

    返回的 solution 字段包含 Markdown + KaTeX 格式的解答文本，
    前端可直接用 MathText 或 KaTeX 渲染。
    """
    if not solve_service.available:
        raise BadRequestError("未配置 AI_API_KEY，无法使用 AI 解题功能")

    async with async_session_factory() as db:
        question = await question_repo.get_by_id(db, question_id)
        if not question:
            raise NotFoundError(f"题目 {question_id} 不存在")
        content = question.content
        question_type = question.type
        options = question.options_list if question.options else None
        answer = question.get_answer_display()

    solution = await solve_service.solve(
        content=content,
        question_type=question_type,
        options=options,
        answer=answer,
    )

    return ApiResponse.ok(data=SolveResponse(
        question_id=question_id,
        solution=solution,
    ))
