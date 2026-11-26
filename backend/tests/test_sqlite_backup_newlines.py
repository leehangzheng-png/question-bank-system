"""SQL string literals must survive Windows dump/restore without newline translation."""
import gzip
import sqlite3
from contextlib import closing

import pytest

from app.config import settings
from app.services.backup_service import BackupService


@pytest.mark.parametrize('text', ['题干\n第二行\n', '题干\r\n第二行\r\n', '甲\r乙\n丙\r\n丁'])
async def test_sqlite_dump_preserves_embedded_newline_bytes(tmp_path, monkeypatch, text):
    source = tmp_path / 'source.db'
    with closing(sqlite3.connect(source)) as db, db:
        db.execute('create table proof (id integer primary key, content text, explanation text)')
        db.execute('insert into proof values (1, ?, ?)', (text, "解析'引号\n" + text))
    monkeypatch.setattr(settings, 'SQLITE_PATH', str(source))
    archive = tmp_path / 'backup.sql.gz'
    await BackupService()._backup_sqlite(archive)
    with closing(sqlite3.connect(tmp_path / 'restored.db')) as restored:
        restored.executescript(gzip.decompress(archive.read_bytes()).decode('utf-8'))
        assert restored.execute('select content,explanation from proof').fetchone() == (text, "解析'引号\n" + text)
