"""Offline, bounded hash repair of a job-owned copy. Never writes the source DB."""
from dataclasses import dataclass, asdict
from contextlib import contextmanager, closing
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from app.services.asset_paths import existing_image_path
from app.services.question_fingerprint import canonical_base_hash, image_fingerprint
from app.services.question_image_fields import question_image_texts
from app.services.image_references import image_references_error

_PROJECT = Path(__file__).resolve().parents[3]
_PUBLIC_ROOTS = (_PROJECT/'frontend/public', _PROJECT/'frontend/dist', _PROJECT/'backend/uploads')


def _private_job(job, uploads, source):
    roots = (uploads, *(_safe(root) for root in _PUBLIC_ROOTS))
    if any(job.is_relative_to(root) for root in roots) or source.is_relative_to(job):
        raise ValueError('Job must be private and separate from source/public roots')


@dataclass(frozen=True)
class HashLimits:
    max_rows: int = 100000
    max_image_bytes: int = 1024 * 1024 * 1024
    max_database_bytes: int = 512 * 1024 * 1024
    max_plan_bytes: int = 32 * 1024 * 1024
    max_images: int = 10000
    seconds: int = 120

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in asdict(self).values()):
            raise ValueError('Limits must be positive integers')


def _safe(path):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part, 'is_junction', lambda: False)():
            raise ValueError('Linked paths are not supported')
    return path.resolve()


def _hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''): digest.update(chunk)
    return digest.hexdigest()


def _json(text):
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out: raise ValueError('Duplicate JSON key')
            out[key] = value
        return out
    return json.loads(text, object_pairs_hook=unique)


def _row_digest(row):
    data = {key: value for key, value in dict(row).items() if key != 'content_hash'}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
        default=lambda value: {'bytes': value.hex()}, allow_nan=False).encode()).hexdigest()


class _Images:
    def __init__(self, root, limits):
        self.root, self.limits = root, limits
        self.bytes = 0; self.cache = {}
        self.deadline = time.monotonic() + limits.seconds

    def check(self):
        if time.monotonic() > self.deadline: raise ValueError('Hash job exceeds time budget')

    def read(self, references):
        if not isinstance(references, list) or any(not isinstance(ref, str) for ref in references):
            return None
        digests = []
        for reference in references:
            self.check()
            path = existing_image_path(self.root, reference)
            if path is None: return None
            stamp = path.stat()
            identity = (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns)
            cached = self.cache.get(reference)
            if cached is not None:
                if cached[0] != identity: raise ValueError('Image changed during hash job')
                digests.append(cached[1]); continue
            if len(self.cache) >= self.limits.max_images: raise ValueError('Too many image files')
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                    self.bytes += len(chunk); self.check()
                    if self.bytes > self.limits.max_image_bytes: raise ValueError('Image bytes exceed budget')
                    digest.update(chunk)
            after = path.stat()
            if identity != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError('Image changed during hash job')
            value = digest.hexdigest(); self.cache[reference] = (identity, value); digests.append(value)
        return digests


def _identity(row, images):
    if 'answer_status' in row.keys() and row['answer_status'] != 'confirmed':
        return None, 'unknown_answer'
    try:
        answer = _json(row['answer']) if isinstance(row['answer'], str) else row['answer']
        options = _json(row['options']) if isinstance(row['options'], str) else row['options']
        base = canonical_base_hash(row['content'], row['type'], options, answer)
    except (ValueError, TypeError, KeyError): return None, 'unknown_answer'
    try: references = _json(row['images']) if isinstance(row['images'], str) else row['images']
    except (ValueError, TypeError): return None, 'missing_image'
    if references is None: references = []
    if not isinstance(references, list): return None, 'missing_image'
    question = dict(row); question.update(options=options, answer=answer)
    if image_references_error([(str(index), text) for index,text in enumerate(question_image_texts(question))], len(references)):
        return None, 'invalid_reference'
    digests = images.read(references)
    if digests is None: return None, 'missing_image'
    return image_fingerprint(base, digests), 'ready'


@contextmanager
def _readonly(path):
    db = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)
    db.row_factory = sqlite3.Row
    try: yield db
    finally: db.close()


def _offline(path):
    if not path.is_file(): raise ValueError('Offline SQLite source does not exist')
    for suffix in ('-wal', '-journal'):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError('Source must be an offline copy without WAL/journal')


def prepare_hash_job(source, uploads, job, *, limits=None):
    limits = limits or HashLimits()
    source, uploads, job = _safe(source), _safe(uploads), _safe(job)
    _private_job(job, uploads, source)
    _offline(source)
    if not uploads.is_dir():
        raise ValueError('Job must be private and separate from source/uploads')
    if source.stat().st_size > limits.max_database_bytes: raise ValueError('Database exceeds budget')
    original = _hash(source)
    job.mkdir()  # Refuse replacing an existing job.
    backup, candidate, plan = job/'backup.sqlite3', job/'candidate.sqlite3', job/'plan.jsonl'
    with _readonly(source) as src, closing(sqlite3.connect(backup)) as dst:
        src.backup(dst, pages=256)
    if _hash(source) != original: raise ValueError('Source changed during snapshot')
    _offline(source)
    images = _Images(uploads, limits); count = plan_bytes = previous = 0
    with _readonly(backup) as db, plan.open('xb') as out:
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok': raise ValueError('Invalid source snapshot')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(questions)')}
        if not {'id','type','subject_id','content','options','answer','images','content_hash'} <= columns:
            raise ValueError('Unsupported question schema')
        for row in db.execute('SELECT * FROM questions ORDER BY id'):
            images.check(); count += 1
            if count > limits.max_rows: raise ValueError('Question count exceeds budget')
            if type(row['id']) is not int or row['id'] <= previous: raise ValueError('Invalid source question IDs')
            previous = row['id']
            value, status = _identity(row, images)
            entry = {'id': row['id'], 'row_digest': _row_digest(row), 'old_hash': row['content_hash'],
                     'new_hash': value, 'status': status}
            line = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n').encode()
            plan_bytes += len(line)
            if plan_bytes > limits.max_plan_bytes: raise ValueError('Plan exceeds budget')
            out.write(line)
    with _readonly(backup) as src, closing(sqlite3.connect(candidate)) as dst: src.backup(dst, pages=256)
    state = {'version': 1, 'complete': True, 'source': str(source), 'source_sha256': original,
             'uploads': str(uploads), 'backup_sha256': _hash(backup), 'plan_sha256': _hash(plan),
             'rows': count, 'image_bytes': images.bytes, 'limits': asdict(limits)}
    (job/'job.json').write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return state


def apply_hash_job(job, *, batch_size=100, max_batches=None):
    if type(batch_size) is not int or not 1 <= batch_size <= 500:
        raise ValueError('Batch size must be 1..500')
    if max_batches is not None and (type(max_batches) is not int or max_batches < 1):
        raise ValueError('Max batches must be a positive integer')
    job = _safe(job)
    state_file = _safe(job/'job.json')
    if state_file.stat().st_size > 8192: raise ValueError('Invalid job metadata')
    state = _json(state_file.read_text(encoding='utf-8'))
    if state.get('version') != 1 or state.get('complete') is not True: raise ValueError('Incomplete job')
    _private_job(job, _safe(state['uploads']), _safe(state['source']))
    limits = HashLimits(**state['limits'])
    backup, candidate, plan = [_safe(job/name) for name in ('backup.sqlite3','candidate.sqlite3','plan.jsonl')]
    if candidate.stat().st_nlink != 1 or candidate in (Path(state['source']), backup):
        raise ValueError('Candidate must be the independent job copy')
    _offline(candidate); _offline(backup)
    if candidate.stat().st_size > limits.max_database_bytes or plan.stat().st_size > limits.max_plan_bytes:
        raise ValueError('Job exceeds budget')
    data = plan.read_bytes()
    if len(data) > limits.max_plan_bytes or _hash(backup) != state['backup_sha256'] or hashlib.sha256(data).hexdigest() != state['plan_sha256']:
        raise ValueError('Backup or plan changed')
    entries = [_json(line) for line in data.decode('utf-8').splitlines()]
    ids = [entry['id'] for entry in entries]
    if len(entries) != state['rows'] or len(ids) > limits.max_rows or any(type(qid) is not int or qid <= 0 for qid in ids) or ids != sorted(set(ids)):
        raise ValueError('Invalid row plan')
    images = _Images(_safe(state['uploads']), limits)
    updated = already = skipped = batches = 0
    with closing(sqlite3.connect(candidate, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("SELECT count(*) FROM sqlite_master WHERE type='trigger' AND tbl_name='questions'").fetchone()[0]:
            raise ValueError('Question triggers are not supported by offline repair')
        version = db.execute('PRAGMA data_version').fetchone()[0]
        if [row[0] for row in db.execute('SELECT id FROM questions ORDER BY id LIMIT ?', (len(ids)+1,))] != ids:
            raise ValueError('Candidate question membership changed')
        for start in range(0, len(entries), batch_size):
            images.check(); changed = 0
            try:
                db.execute('BEGIN IMMEDIATE')
                if db.execute('PRAGMA data_version').fetchone()[0] != version:
                    raise ValueError('Candidate changed between batches; prior batches remain committed')
                for entry in entries[start:start+batch_size]:
                    row = db.execute('SELECT * FROM questions WHERE id=?', (entry['id'],)).fetchone()
                    if row is None or _row_digest(row) != entry['row_digest']:
                        raise ValueError('Candidate question changed; batch rolled back')
                    value, status = _identity(row, images)
                    if entry['status'] in ('unknown_answer','missing_image','invalid_reference'):
                        if status != entry['status'] or row['content_hash'] != entry['old_hash']:
                            raise ValueError('Skipped evidence changed; prepare a new job')
                        skipped += 1; continue
                    if entry['status'] != 'ready': raise ValueError('Invalid plan status')
                    if status != 'ready' or value != entry['new_hash']:
                        raise ValueError('Candidate image/answer changed; batch rolled back')
                    if row['content_hash'] == value:
                        already += 1; continue
                    if row['content_hash'] != entry['old_hash']:
                        raise ValueError('Candidate hash changed; batch rolled back')
                    db.execute('UPDATE questions SET content_hash=? WHERE id=? AND content_hash IS ?',
                               (value, entry['id'], entry['old_hash']))
                    changed += 1
                db.commit()
            except BaseException:
                db.rollback(); raise
            updated += changed; batches += bool(changed)
            if max_batches is not None and batches >= max_batches:
                return {'updated': updated, 'already_current': already, 'skipped': skipped,
                        'batches': batches, 'remaining': start+batch_size < len(entries)}
    return {'updated': updated, 'already_current': already, 'skipped': skipped, 'batches': batches, 'remaining': False}
