"""An explicit independent read-only connection holds one snapshot for all batches."""
from pathlib import Path
from collections.abc import AsyncIterator
import sqlite3
from sqlalchemy import URL, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import selectinload
from app.models.question import Question
from app.models.subject import Subject
from app.services.export_tasks.contracts import ExportRow


def wal_version_is_safe(version: tuple[int, ...]) -> bool:
    return version >= (3, 51, 3) or ((3, 50, 7) <= version < (3, 51)) or ((3, 44, 6) <= version < (3, 45))


async def prepare_export_database(session_factory) -> None:
    """Parent-only startup gate, repeated after restore; workers never change modes."""
    engine = session_factory.kw['bind']
    if engine.dialect.name != 'sqlite':
        return
    if not wal_version_is_safe(sqlite3.sqlite_version_info):
        raise RuntimeError('SQLite WAL requires a patched SQLite runtime (3.51.3+ or official backport)')
    async with engine.connect() as connection:
        mode = (await connection.execute(text('PRAGMA journal_mode=WAL'))).scalar_one()
        await connection.commit()
    if str(mode).lower() != 'wal':
        raise RuntimeError('SQLite export database requires WAL mode')

class ExportReadError(RuntimeError):
    code = 'question_changed'

def readonly_engine(config):
    if config.get('db_type') == 'sqlite':
        if not wal_version_is_safe(sqlite3.sqlite_version_info):
            raise RuntimeError('SQLite export reader requires the patched project runtime')
        import aiosqlite
        # URI read-only mode rejects missing paths and all writes at the driver.
        uri = Path(config['sqlite_path']).absolute().as_uri() + '?mode=ro'
        async def connect():
            connection = await aiosqlite.connect(uri, uri=True)
            try:
                await connection.execute('PRAGMA query_only=ON')
                return connection
            except BaseException:
                await connection.close()
                raise
        return create_async_engine('sqlite+aiosqlite://', async_creator=connect)
    if config.get('db_type') == 'mysql':
        url = URL.create('mysql+aiomysql', username=config['user'], password=config['password'],
                         host=config['host'], port=int(config['port']), database=config['database'],
                         query={'charset': 'utf8mb4'})
        return create_async_engine(url, pool_size=1, max_overflow=0)
    raise ExportReadError('unsupported export database')


async def read_export_batches(config: dict[str, str], ids: tuple[int, ...], batch_size: int,
                              *, include_exchange: bool = False) -> AsyncIterator[list[ExportRow]]:
    if batch_size < 1 or not ids:
        raise ExportReadError('invalid export membership')
    ordered = tuple(sorted(set(ids)))
    engine = readonly_engine(config)
    try:
        async with engine.connect() as connection:
            if config['db_type'] == 'sqlite':
                # Explicit BEGIN is required with SQLite's legacy SELECT transaction mode.
                await connection.execute(text('BEGIN'))
            else:
                # MySQL consistent snapshots require REPEATABLE READ (InnoDB).
                await connection.execute(text('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ'))
                await connection.commit()
                await connection.execute(text('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY'))
            try:
                async with AsyncSession(bind=connection, expire_on_commit=False) as db:
                    subject_cache = {}

                    async def subject_path(identifier):
                        path, seen = [], set()
                        while identifier is not None:
                            if identifier in seen or len(path) >= 32:
                                raise ExportReadError('invalid subject hierarchy')
                            seen.add(identifier)
                            if identifier not in subject_cache:
                                if len(subject_cache) >= 10000:
                                    raise ExportReadError('subject budget exceeded')
                                subject = (await db.execute(select(Subject.id, Subject.name,
                                    Subject.parent_id, Subject.sort).where(Subject.id == identifier))).mappings().one_or_none()
                                if subject is None:
                                    raise ExportReadError('subject missing')
                                subject_cache[identifier] = dict(subject)
                            node = subject_cache[identifier]
                            path.append(node)
                            identifier = node['parent_id']
                        return list(reversed(path))

                    for offset in range(0, len(ordered), batch_size):
                        batch_ids = ordered[offset:offset + batch_size]
                        stmt = select(Question).where(Question.id.in_(batch_ids)).order_by(Question.id).options(
                            selectinload(Question.subject).raiseload('*'), selectinload(Question.tags).raiseload('*'))
                        questions = list((await db.execute(stmt)).scalars())
                        if tuple(question.id for question in questions) != batch_ids:
                            raise ExportReadError('selected questions changed')
                        rows = [dict(id=q.id, type=q.type, subject_name=q.subject.name if q.subject else '',
                            difficulty=q.difficulty, content=q.content or '', options=q.options,
                            answer=q.answer if q.has_confirmed_answer else None,
                            answer_status=q.answer_status, explanation=q.explanation or '',
                            tags=[tag.name for tag in sorted(q.tags, key=lambda tag: tag.id)],
                            images=q.images if isinstance(q.images, list) else q.images,
                            image_count=len(q.images or [])) for q in questions]
                        if include_exchange:
                            for row, question in zip(rows, questions):
                                row.update(subject_id=question.subject_id,
                                    subject_path=await subject_path(question.subject_id),
                                    answer=question.confirmed_answer,
                                    answer_review_original=question.answer_review_original,
                                    explanation=question.explanation)
                        yield rows
                        # No ORM identity-map accumulation across batches.
                        db.expunge_all()
            finally:
                await connection.rollback()
    finally:
        await engine.dispose()
