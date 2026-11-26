"""Test-only independent worker; never uses the application's configured database."""
import asyncio
import json
from pathlib import Path
import sys

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.database import install_sqlite_foreign_keys
from app.exceptions import AppError
from app.services.practice_service import practice_service


async def main():
    path, sid, qid, ready, go, token = sys.argv[1:]
    engine = create_async_engine(f'sqlite+aiosqlite:///{path}', connect_args={'timeout': 5})
    install_sqlite_foreign_keys(engine)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            session = await practice_service.get_session(db, int(sid))
            Path(ready).write_text('ready', encoding='utf-8')
            deadline = asyncio.get_running_loop().time() + 10
            while not Path(go).exists():
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError('test process barrier timed out')
                await asyncio.sleep(.01)
            try:
                result = await practice_service.submit_answer(db, session, int(qid), False, 10,
                    submission_id=None if token == '-' else token)
                await db.commit()
                print(json.dumps({'status': 200, 'result': result}), flush=True)
            except AppError as exc:
                await db.rollback()
                print(json.dumps({'status': exc.status_code}), flush=True)
    finally:
        await engine.dispose()


if __name__ == '__main__':
    asyncio.run(main())
