"""Temporary DB only: independent process exercises the actual hierarchy service."""
import asyncio
import json
from pathlib import Path
import sys
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.database import install_sqlite_foreign_keys
from app.exceptions import AppError
from app.models.subject import Subject
from app.schemas.subject import SubjectUpdate
from app.services.subject_service import subject_service


async def main():
    path, sid, parent, ready, go = sys.argv[1:]
    engine = create_async_engine(f'sqlite+aiosqlite:///{path}', connect_args={'timeout': 5})
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            # Both processes load the same old graph before either mutates it.
            await db.execute(select(Subject.id, Subject.parent_id))
            Path(ready).write_text('ready', encoding='utf-8')
            deadline = asyncio.get_running_loop().time()+10
            while not Path(go).exists():
                if asyncio.get_running_loop().time()>deadline:
                    raise TimeoutError('subject process barrier timed out')
                await asyncio.sleep(.01)
            try:
                await subject_service.update(db, int(sid), SubjectUpdate(parent_id=int(parent)))
                await db.commit()
                print(json.dumps({'status': 200}), flush=True)
            except AppError as exc:
                await db.rollback()
                print(json.dumps({'status': exc.status_code}), flush=True)
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
