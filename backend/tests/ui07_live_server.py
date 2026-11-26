"""Isolated real HTTP backend for UI07 browser journeys (no production lifespan).

The caller owns a fresh temporary directory and stops this exact child through
stdin. Real database, auth, practice, share, signing and file readers run; only
startup provisioning is supplied by this fixture. Never loads project .env.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import socket
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main(directory: Path) -> None:
    assert directory.is_dir() and directory.name.startswith("ui07-live-")
    assert not (directory / "fixture.db").exists(), "fixture must be new"
    from unittest.mock import patch
    from pydantic_settings.sources import DotEnvSettingsSource
    # DotEnvSettingsSource reads files in its constructor, before __call__.
    with patch.object(DotEnvSettingsSource, "_read_env_files", return_value={}):
        import app.config as config

    # Explicitly disable dotenv before importing application/database consumers.
    config.Settings.model_config["env_file"] = None
    config.settings = config.Settings(
        _env_file=None, APP_ENV="test", DB_TYPE="sqlite", DEBUG=False,
        SQLITE_PATH=str(directory / "fixture.db"),
        UPLOAD_DIR=str(directory / "uploads"), BACKUP_DIR=str(directory / "backups"),
        EXPORT_TASK_DIR=str(directory / "exports"), LOG_DIR=str(directory / "logs"),
        TEMPLATE_DIR=str(directory / "templates"), AI_API_KEY="", VISION_AI_API_KEY="",
        SECRET_KEY="ui07-isolated-fixture-signing-key-only",
    )
    from PIL import Image, ImageDraw
    import uvicorn
    from app.database import Base, engine, async_session_factory
    from app.main import app
    from app.models.question import Question
    from app.models.subject import Subject
    from app.models.user import User
    from app.services.auth_service import create_access_token, hash_password

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_session_factory() as db:
        user = User(username="ui07-fixture", password_hash=hash_password("ui07-fixture-only"), role="admin")
        subject = Subject(name="UI07 isolated browser sample")
        db.add_all([user, subject])
        await db.flush()
        questions = []
        for kind in (1, 5):
            q = Question(type=kind, subject_id=subject.id, difficulty=3, answer_status="confirmed",
                         content='题干 {{img:0}} $x<y$ <img src=x onerror="window.__xss=1">',
                         options=['A. 选项 {{img:1}} $a<b$', 'B. 其他选项'] if kind == 1 else None,
                         answer='A' if kind == 1 else r'答案 {{img:2}} $$\begin{aligned}x&=1\\y&=2\end{aligned}$$',
                         explanation=r'解析 {{img:3}} $\text{"<tag> \& value"}$ <script>window.__xss=1</script>', images=[])
            db.add(q)
            await db.flush()
            q.images = [f"q/{q.id}/field-{index}.png" for index in range(4)]
            digests = []
            for index, reference in enumerate(q.images):
                path = directory / "uploads" / reference
                path.parent.mkdir(parents=True, exist_ok=True)
                bitmap = Image.new("RGB", (120, 60), "white")
                ImageDraw.Draw(bitmap).polygon([(10, 50), (60, 10), (110, 50)], outline=["blue", "red", "green", "purple"][index], width=2)
                bitmap.save(path)
                digests.append(hashlib.sha256(path.read_bytes()).hexdigest())
            questions.append({"id": q.id, "type": kind, "images": digests})
        await db.commit()
        token = create_access_token({"sub": user.username})
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", access_log=False))
    def stop():
        sys.stdin.readline()
        server.should_exit = True
    threading.Thread(target=stop, daemon=True).start()
    print(json.dumps({"origin": f"http://127.0.0.1:{sock.getsockname()[1]}", "token": token, "questions": questions}), flush=True)
    try:
        await server.serve(sockets=[sock])
    finally:
        await engine.dispose()
        sock.close()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve()))
