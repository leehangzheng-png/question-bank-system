"""One set of predicates for list queries, counts and export membership."""
from sqlalchemy import Select, false, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.favorite import FavoriteFolder, FavoriteItem
from app.models.question import Question
from app.models.tag import Tag
from app.schemas.question_filter import QuestionFilter


async def expand_subject_scope(db: AsyncSession, filters: QuestionFilter) -> QuestionFilter:
    """把 subject_id 重算成整棵子树（含自身）。

    所有按科目筛题目的读路径都必须先过这里，避免出现「列表按子树、导出按精确」
    这种两套判据——那正是 P2 复审抓到的同类问题。
    """
    if filters.subject_id is None:
        return filters
    from app.services.subject_service import subtree_ids

    return filters.model_copy(update={'subject_subtree_ids': await subtree_ids(db, filters.subject_id)})


def apply_question_filter(stmt: Select, filters: QuestionFilter,
                          *, favorite_user_id: int | None = None) -> Select:
    if filters.answer_status is not None:
        stmt = stmt.where(Question.answer_status == filters.answer_status)
    if filters.keyword:
        stmt = stmt.where(Question.content.ilike(f'%{filters.keyword}%'))
    if filters.type is not None:
        stmt = stmt.where(Question.type == filters.type)
    if filters.subject_id is not None:
        # 子树展开过就按子树筛；没展开时等价于旧的精确匹配，不改变未接入展开的调用方。
        scope = filters.subject_subtree_ids or [filters.subject_id]
        stmt = stmt.where(Question.subject_id.in_(scope))
    if filters.difficulty:
        values = filters.difficulty if isinstance(filters.difficulty, list) else [filters.difficulty]
        stmt = stmt.where(Question.difficulty.in_(values))
    if filters.tag_ids:
        stmt = stmt.where(Question.tags.any(Tag.id.in_(filters.tag_ids)))
    if filters.favorite_folder_ids:
        # 收藏夹只对所有者可见：没有用户上下文时直接返回空集，绝不能退化成"不筛"。
        if favorite_user_id is None:
            return stmt.where(false())
        stmt = stmt.where(Question.id.in_(
            select(FavoriteItem.question_id)
            .join(FavoriteFolder, FavoriteFolder.id == FavoriteItem.folder_id)
            .where(FavoriteFolder.user_id == favorite_user_id,
                   FavoriteFolder.id.in_(filters.favorite_folder_ids))))
    return stmt
