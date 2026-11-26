"""Disposable, bounded, cross-instance vector cache; never authoritative data."""
from __future__ import annotations

import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3
import struct
import time
from uuid import uuid4

from app.services.embedding_vectors import normalized, valid_vector

_time = time.time


class IndexUnavailable(RuntimeError):
    pass


class EmbeddingIndex:
    def __init__(self, path, *, max_entries=100000, max_bytes=512 * 1024 * 1024):
        self.path = Path(path)
        self.max_entries = max_entries
        self.max_bytes = max_bytes

    def _connect(self):
        if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
            raise IndexUnavailable('Embedding index unavailable')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=0.2)
        try:
            # Schema identity and initialization must share one snapshot/lock.
            # Audit before modifying even cache PRAGMAs on an unknown file.
            db.execute('BEGIN IMMEDIATE')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if version not in (0, 1) or (version == 0 and tables) or (version == 1 and tables != {'vectors', 'claims'}):
                raise IndexUnavailable('Embedding index schema requires manual removal and rebuild')
            page_size = db.execute('PRAGMA page_size').fetchone()[0]
            allowed = max(1, self.max_bytes // page_size)
            if db.execute(f'PRAGMA max_page_count={allowed}').fetchone()[0] > allowed:
                raise IndexUnavailable('Embedding index size budget exceeded')
            if version == 0:
                db.execute('CREATE TABLE vectors(key TEXT PRIMARY KEY, dimensions INTEGER NOT NULL, vector BLOB NOT NULL, stored REAL NOT NULL, expires REAL NOT NULL)')
                db.execute('CREATE INDEX ix_vector_expiry ON vectors(expires)')
                db.execute('CREATE TABLE claims(identity TEXT PRIMARY KEY, token TEXT, lease REAL NOT NULL, cooldown REAL NOT NULL)')
                db.execute('PRAGMA user_version=1')
            db.commit()
            db.execute('PRAGMA journal_mode=DELETE')
            db.execute('PRAGMA synchronous=FULL')
            return db
        except BaseException:
            db.close()
            raise

    async def _run(self, operation, *args):
        def run():
            try:
                with closing(self._connect()) as db:
                    return operation(db, *args)
            except (sqlite3.Error, OSError, ValueError, OverflowError, struct.error):
                raise IndexUnavailable('Embedding index unavailable') from None
        return await asyncio.to_thread(run)

    async def read(self, keys, dimensions):
        if not keys:
            return {}
        def read(db):
            result = {}
            for start in range(0, len(keys), 256):
                batch = keys[start:start + 256]
                marks = ','.join('?' for _ in batch)
                for key, size, blob in db.execute(f'SELECT key,dimensions,vector FROM vectors WHERE key IN ({marks}) AND expires>?', (*batch, _time())):
                    if size != dimensions or not isinstance(blob, bytes) or len(blob) != dimensions * 4:
                        continue
                    try:
                        result[key] = valid_vector(list(struct.unpack(f'<{dimensions}f', blob)), dimensions)
                    except (ValueError, struct.error):
                        continue
            return result
        return await self._run(read)

    async def claim(self, identity):
        def claim(db):
            with db:
                db.execute('BEGIN IMMEDIATE')
                current = db.execute('SELECT lease,cooldown FROM claims WHERE identity=?', (identity,)).fetchone()
                if current and max(current) > _time():
                    return None
                token = str(uuid4())
                db.execute('DELETE FROM claims WHERE lease<? AND cooldown<?', (_time() - 86400, _time() - 86400))
                db.execute('INSERT INTO claims VALUES(?,?,?,0) ON CONFLICT(identity) DO UPDATE SET token=excluded.token,lease=excluded.lease,cooldown=0', (identity, token, _time() + 30))
                return token
        return await self._run(claim)

    async def put(self, identity, token, entries, dimensions, *, ttl=7 * 86400):
        def put(db):
            packed = [(key, dimensions, struct.pack(f'<{dimensions}f', *normalized(vector, dimensions)), _time(), _time() + ttl)
                      for key, vector in entries.items()]
            with db:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM claims WHERE identity=? AND token=? AND lease>?', (identity, token, _time())).fetchone():
                    return False
                db.execute('DELETE FROM vectors WHERE expires<=?', (_time(),))
                db.executemany('INSERT INTO vectors VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET dimensions=excluded.dimensions,vector=excluded.vector,stored=excluded.stored,expires=excluded.expires', packed)
                count = db.execute('SELECT COUNT(*) FROM vectors').fetchone()[0]
                if count > self.max_entries:
                    db.execute('DELETE FROM vectors WHERE key IN (SELECT key FROM vectors ORDER BY stored,key LIMIT ?)', (count - self.max_entries,))
                if not db.execute('SELECT 1 FROM claims WHERE identity=? AND token=? AND lease>?', (identity, token, _time())).fetchone():
                    db.rollback()
                    return False
                return True
        return await self._run(put)

    async def release(self, identity, token, *, failed=False):
        def release(db):
            with db:
                db.execute('UPDATE claims SET token=NULL,lease=0,cooldown=? WHERE identity=? AND token=?', (_time() + 30 if failed else 0, identity, token))
        return await self._run(release)
