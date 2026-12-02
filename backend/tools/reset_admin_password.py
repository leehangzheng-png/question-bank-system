"""Interactively reset a local account password.

Passwords are never accepted on the command line, so they do not appear in
shell history or process listings. Run from the backend directory:

    python tools/reset_admin_password.py admin

Input is hidden (no echo, not even asterisks). Add --show if you need to see
what you type, for example when a terminal or input method swallows keystrokes:

    python tools/reset_admin_password.py admin --show
"""
from __future__ import annotations

import asyncio
import getpass
from pathlib import Path
import sys

# Running this file as a script puts tools/ on sys.path, not the backend root,
# so "from app..." would fail with ModuleNotFoundError. Anchor the backend root
# the same way tools/migrate.py does.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select

from app.database import async_session_factory, engine
from app.models.user import User
from app.services.auth_service import hash_password


def _read_password(prompt: str, show: bool) -> str:
    if show:
        return input(prompt)
    return getpass.getpass(prompt)


async def reset(username: str, show: bool = False) -> int:
    password = _read_password("New password (16-72 UTF-8 bytes): ", show)
    confirm = _read_password("Repeat new password: ", show)
    if password != confirm:
        print("Passwords do not match.", file=sys.stderr)
        return 2
    encoded = password.encode("utf-8")
    if not 16 <= len(encoded) <= 72:
        print("Password must be 16-72 UTF-8 bytes.", file=sys.stderr)
        return 2

    async with async_session_factory() as db:
        user = await db.scalar(select(User).where(User.username == username))
        if user is None:
            print(f"User not found: {username}", file=sys.stderr)
            return 1
        user.password_hash = hash_password(password)
        await db.commit()
    await engine.dispose()
    print(f"Password updated for {username}.")
    return 0


def main() -> int:
    positional = [value for value in sys.argv[1:] if not value.startswith("--")]
    show = "--show" in sys.argv[1:]
    username = positional[0] if positional else "admin"
    if show:
        print("提示：口令会显示在屏幕上，注意周围环境。")
    return asyncio.run(reset(username, show))


if __name__ == "__main__":
    raise SystemExit(main())