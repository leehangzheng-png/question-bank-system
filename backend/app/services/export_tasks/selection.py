"""Bounded membership snapshot; content is read later in the worker."""
from sqlalchemy import func, select
from app.exceptions import PayloadTooLargeError, ValidationError
from app.models.question import Question
from app.repositories.question_filters import apply_question_filter, expand_subject_scope
from app.schemas.export_task import ExportSelection


async def selection_query(db, selection: ExportSelection, user_id: int | None = None):
    """导出成员查询的唯一构造点：预览计数与真实下载必须走同一个函数。

    科目子树在这里由服务端展开。导出请求里的 filters 来自客户端，所以任何
    客户端传来的 subject_subtree_ids 都会被覆盖——否则等于把「筛哪些科目」交给调用方。
    收藏夹筛选同样用服务端注入的 user_id，客户端传不了别人的收藏夹。
    """
    if selection.scope == 'filtered' and selection.filters is not None:
        selection = selection.model_copy(
            update={'filters': await expand_subject_scope(db, selection.filters)})
    stmt = select(Question.id)
    if selection.scope == 'selected':
        return stmt.where(Question.id.in_(set(selection.question_ids)))
    if selection.scope == 'filtered':
        stmt = apply_question_filter(stmt, selection.filters, favorite_user_id=user_id)
    return stmt


async def resolve_export_ids(db, selection: ExportSelection, max_questions: int,
                             user_id: int | None = None) -> tuple[int, ...]:
    selected = set(selection.question_ids or ())
    if len(selected) > max_questions:
        raise PayloadTooLargeError(f'一次最多导出 {max_questions} 道题，请缩小范围')
    ids = tuple((await db.execute((await selection_query(db, selection, user_id))
        .order_by(Question.id).limit(max_questions + 1))).scalars())
    if len(ids) > max_questions:
        raise PayloadTooLargeError(f'一次最多导出 {max_questions} 道题，请缩小范围')
    if not ids:
        raise ValidationError('导出范围内没有题目')
    if selection.scope == 'selected' and set(ids) != selected:
        raise ValidationError('部分勾选题目已不存在，请重新选择')
    return ids


async def preview_export_count(db, selection: ExportSelection, user_id: int | None = None) -> int:
    return (await db.execute(select(func.count())
        .select_from((await selection_query(db, selection, user_id)).subquery()))).scalar_one()
