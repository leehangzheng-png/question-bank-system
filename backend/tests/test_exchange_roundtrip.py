"""Actual bounded worker -> empty database import -> worker exchange fidelity."""
import hashlib
from sqlalchemy import delete, select
import pytest

from app.models.question import Question
from app.models.subject import Subject
from app.models.tag import Tag
from app.services.exchange_package import read_package
from tests.export_task_support import export_db
from tests.test_exchange_import import exchange_env, counts
from tests.test_export_task_worker import make_spec, run_real


def semantic(package):
    manifest = package.manifest.model_dump()
    subjects = {s['id']: s for s in manifest['subjects']}
    def chain(identifier):
        node = subjects[identifier]
        return (chain(node['parent_id']) if node['parent_id'] else []) + [(node['name'], node['sort'])]
    rows = []
    for question in manifest['questions']:
        question.pop('id')
        question['subject_path'] = chain(question.pop('subject_id'))
        question['tags'].sort()
        rows.append(question)
    return sorted(rows, key=lambda q: q['content']), package.assets


@pytest.mark.asyncio
async def test_worker_empty_target_and_second_worker_preserve_package(export_db, exchange_env, tmp_path):
    env = exchange_env
    spec = make_spec(export_db, tmp_path / 'source', format='qbank', ids=tuple(range(1, 7)))
    image = spec.upload_root / 'q/1/shared.png'
    image.parent.mkdir(parents=True)
    image.write_bytes(next(iter(env.assets.values())))
    async with export_db.factory.begin() as db:
        root = await db.get(Subject, 1)
        root.name = '数学'
        db.add(Subject(id=2, name='第一章', parent_id=1, sort=2))
        tag = Tag(name='标签')
        db.add(tag)
        await db.flush()
        for source in env.manifest['questions']:
            question = await db.get(Question, source['id'])
            for key, value in source.items():
                if key not in ('id', 'tags', 'images'):
                    setattr(question, key, value)
            question.images = ['q/1/shared.png']
            question.tags = [tag]
        # Distinct same-name sibling remains distinct after import.
        db.add(Subject(id=3, name='第一章', parent_id=1, sort=3))
        await db.flush()
        (await db.get(Question, 6)).subject_id = 3
    outcome = await run_real(spec)
    assert outcome.error_code is None, outcome
    payload = (spec.work_dir / 'result.qbank.part').read_bytes()
    source = read_package(payload)
    async with env.factory.begin() as db:
        await db.execute(delete(Subject))
        db.add(Tag(name='标签'))
    assert await counts(env) == (0, 0, 1, 0)
    receipt = await env.service.confirm(payload, 'roundtrip.qbank', hashlib.sha256(payload).hexdigest(), 17)
    assert receipt['success'] == 6
    assert await counts(env) == (6, 3, 1, 1)
    async with env.factory() as db:
        ids = tuple((await db.scalars(select(Question.id).order_by(Question.id))).all())
    second = make_spec(env, tmp_path / 'target', format='qbank', ids=ids).model_copy(update={'upload_root': env.images._upload_root})
    outcome2 = await run_real(second)
    assert outcome2.error_code is None, outcome2
    restored = read_package((second.work_dir / 'result.qbank.part').read_bytes())
    assert semantic(source) == semantic(restored)
