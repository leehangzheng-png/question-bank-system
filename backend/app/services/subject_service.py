"""Transactional hierarchy validation and explicit subject deletion policy."""
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, delete, event, inspect
from sqlalchemy.orm import noload, Session

from app.exceptions import BadRequestError, ConflictError, NotFoundError
from app.models.subject import Subject
from app.models.question import Question
from app.schemas.subject import SubjectCreate, SubjectUpdate
from app.services.cache_service import cache, CACHE_SUBJECT_TREE

MAX_SUBJECT_DEPTH = 32


async def subtree_ids(db: AsyncSession, subject_id: int) -> list[int]:
    """科目自身 + 全部后代。

    读路径用它把「选一个上层科目」展开成「它的整棵子树」，否则题挂在叶子时，
    点「数学」或「八年级」一条都筛不出来（历史实现是 Question.subject_id 精确匹配）。
    这里刻意不加写锁、不校验层级合法性：筛选是只读操作，历史数据哪怕成环也必须
    能出结果，所以用 seen 保证终止，而不是像写路径那样抛错。
    """
    rows = (await db.execute(select(Subject.id, Subject.parent_id))).all()
    known = {row.id for row in rows}
    if subject_id not in known:
        return [subject_id]
    children: dict[int, list[int]] = {}
    for row in rows:
        if row.parent_id is not None:
            children.setdefault(row.parent_id, []).append(row.id)
    found, stack, seen = [], [subject_id], {subject_id}
    while stack:
        current = stack.pop()
        found.append(current)
        for child in children.get(current, ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return sorted(found)


def validate_hierarchy(parents: dict[int, int | None], *, historical: bool = False) -> None:
    error = ConflictError if historical else BadRequestError
    depths = {}
    for start in parents:
        path, seen = [], set()
        current = start
        while current is not None and current not in depths:
            if current not in parents:
                raise error('科目层级存在无效父级，请先修复历史数据')
            if current in seen:
                raise error('科目不能指向自身或后代，科目层级不能成环')
            seen.add(current)
            path.append(current)
            current = parents[current]
        depth = depths.get(current, 0)
        for item in reversed(path):
            depth += 1
            if depth > MAX_SUBJECT_DEPTH:
                raise error(f'科目层级不能超过{MAX_SUBJECT_DEPTH}层')
            depths[item] = depth


class SubjectService:
    cache_generation = 0

    async def _lock_graph(self, db: AsyncSession) -> dict[int, int | None]:
        # A database write fence, held through the caller's commit/rollback.
        # All hierarchy writers visit the same subject rows before reading;
        # current reads below also bypass MySQL's earlier transaction snapshot.
        # An empty graph can only accept independent roots, which cannot cycle.
        await db.execute(update(Subject).values(sort=Subject.sort)
            .execution_options(synchronize_session=False))
        rows = (await db.execute(select(Subject.id, Subject.parent_id)
            .order_by(Subject.id).with_for_update())).all()
        parents = {row.id: row.parent_id for row in rows}
        validate_hierarchy(parents, historical=True)
        return parents

    def invalidate_tree(self, db: AsyncSession | Session) -> None:
        session = db.sync_session if isinstance(db, AsyncSession) else db
        self.cache_generation += 1
        cache.delete(CACHE_SUBJECT_TREE)
        session.info['_subject_tree_pending'] = True
        if session.info.get('_subject_tree_commit_hook'):
            return
        session.info['_subject_tree_commit_hook'] = True

        def committed(session):
            if session.in_nested_transaction():
                return
            if session.info.pop('_subject_tree_pending', False):
                self.cache_generation += 1
                cache.delete(CACHE_SUBJECT_TREE)

        def rolled_back(session, _previous_transaction):
            if not session.in_transaction():
                session.info.pop('_subject_tree_pending', None)

        event.listen(session, 'after_commit', committed)
        event.listen(session, 'after_soft_rollback', rolled_back)

    @staticmethod
    async def _subject(db: AsyncSession, subject_id: int) -> Subject:
        return (await db.execute(select(Subject).where(Subject.id == subject_id)
            .options(noload(Subject.questions))
            .execution_options(populate_existing=True))).scalar_one()

    async def create(self, db: AsyncSession, body: SubjectCreate) -> Subject:
        parents = await self._lock_graph(db)
        if body.parent_id is not None and body.parent_id not in parents:
            raise NotFoundError('父科目不存在')
        # Temporary negative key cannot collide with generated positive IDs.
        validate_hierarchy({**parents, -1: body.parent_id})
        subject = Subject(**body.model_dump())
        db.add(subject)
        await db.flush()
        self.invalidate_tree(db)
        return subject

    async def update(self, db: AsyncSession, subject_id: int, body: SubjectUpdate) -> Subject:
        parents = await self._lock_graph(db)
        if subject_id not in parents:
            raise NotFoundError(f'科目不存在: id={subject_id}')
        values = body.model_dump(exclude_unset=True)
        if 'parent_id' in values:
            parent_id = values['parent_id']
            if parent_id is not None and parent_id not in parents:
                raise NotFoundError('父科目不存在')
            validate_hierarchy({**parents, subject_id: parent_id})
        if values:
            await db.execute(update(Subject).where(Subject.id == subject_id).values(**values))
            await db.flush()
            self.invalidate_tree(db)
        return await self._subject(db, subject_id)

    async def delete(self, db: AsyncSession, subject_id: int) -> None:
        parents = await self._lock_graph(db)
        if subject_id not in parents:
            raise NotFoundError(f'科目不存在: id={subject_id}')
        referenced = (await db.execute(select(Question.id).where(Question.subject_id == subject_id)
            .order_by(Question.id).limit(1).with_for_update())).first()
        if referenced is not None:
            raise ConflictError('科目下仍有题目，不能删除；请先转移题目')
        await db.execute(update(Subject).where(Subject.parent_id == subject_id).values(parent_id=None))
        # Core delete avoids ORM attempting to null required question FKs.
        await db.execute(delete(Subject).where(Subject.id == subject_id))
        await db.flush()
        self.invalidate_tree(db)


subject_service = SubjectService()


@event.listens_for(Session, 'before_flush')
def _invalidate_question_counts(session, _flush_context, _instances):
    # All supported question CRUD/import paths flush ORM objects. Cover them at
    # that shared boundary, including per-row import savepoints; content-only
    # edits do not change the count. Root commit evicts concurrent refills.
    changed = any(isinstance(item, Question) for item in session.new | session.deleted)
    if not changed:
        changed = any(isinstance(item, Question) and inspect(item).attrs.subject_id.history.has_changes()
                      for item in session.dirty)
    if changed:
        subject_service.invalidate_tree(session)
