"""难度判档的自动触发与单题判档：新题入库后自己打星，失败不动星级。

v2.5 校准（区间 0–2 / 3–5 / 6–7 / 8）是产品决定，不是模型决定；这里只验证
"什么时候判、判失败怎么办、用户显式选星级时听谁的"。
"""
import asyncio
import json

import pytest

from app.models.question import Question
from app.models.subject import Subject
from app.services import difficulty_service as svc
from app.services.difficulty_rubric import RubricError
from app.services.llm_client import LLMError


class FakeClient:
    def __init__(self, payload: str | dict | Exception):
        if isinstance(payload, Exception):
            self.payload, self.boom = None, payload
        else:
            self.payload = json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else payload
            self.boom = None

    async def chat(self, *args, **kwargs):
        if self.boom:
            raise self.boom
        return self.payload


def _patch_client(monkeypatch, fake):
    monkeypatch.setattr(svc, 'LLMClient', lambda *a, **k: fake)


async def _make_question(db_session, content='计算 $1+1$'):
    subject = Subject(name='自动判档科目' + content[:4])
    db_session.add(subject)
    await db_session.flush()
    question = Question(type=4, subject_id=subject.id, difficulty=3, content=content,
                        options=None, answer='2', answer_status='confirmed', images=[])
    db_session.add(question)
    await db_session.flush()
    return question


async def test_judge_one_writes_stars_for_a_single_question(db_session, monkeypatch):
    question = await _make_question(db_session)
    _patch_client(monkeypatch, FakeClient({'items': [
        {'id': question.id, 'b': 3, 'c': 2, 'd': 1, 'e': 1, 'knowledge_points': 3,
         'cross_module': True, 'basis': '构造 + 分类讨论'}]}))
    decision = await svc.judge_one(question.id, session=db_session)
    assert (decision.total, decision.level, decision.stars) == (7, '综合', 4)
    refreshed = await db_session.get(Question, question.id)
    assert refreshed.difficulty == 4


async def test_auto_judge_swallows_model_failure_and_keeps_the_old_stars(db_session, monkeypatch):
    question = await _make_question(db_session, '失败也要安静')
    question.difficulty = 3
    await db_session.flush()
    _patch_client(monkeypatch, FakeClient(LLMError('上游 503')))

    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(svc.asyncio, 'sleep', no_sleep)
    await svc._auto_judge(question.id)          # 不抛异常
    refreshed = await db_session.get(Question, question.id)
    assert refreshed.difficulty == 3, '判档失败时不许改星级'


async def test_auto_judge_retries_until_the_row_is_visible(db_session, monkeypatch):
    question = await _make_question(db_session, '晚一点才可见')
    calls = {'n': 0}
    original = svc.judge_one

    async def flaky(question_id, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise LookupError(question_id)      # 模拟业务事务还没提交
        return await original(question_id, session=db_session)

    monkeypatch.setattr(svc, 'judge_one', flaky)
    _patch_client(monkeypatch, FakeClient({'items': [
        {'id': question.id, 'b': 1, 'c': 1, 'd': 0, 'e': 0, 'knowledge_points': 1}]}))

    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(svc.asyncio, 'sleep', no_sleep)
    await svc._auto_judge(question.id)
    assert calls['n'] >= 2
    refreshed = await db_session.get(Question, question.id)
    assert refreshed.difficulty == 2, '重试成功后应按判档结果写回星级'


def _use_current_session(monkeypatch, session):
    """让 judge_one 的生产路径（自己开 session）复用测试事务，才看得见未提交的题。"""
    from contextlib import asynccontextmanager

    import app.database as app_database

    @asynccontextmanager
    async def factory():
        yield session

    monkeypatch.setattr(app_database, 'async_session_factory', factory)


async def test_judge_one_discards_the_verdict_when_the_question_changed_meanwhile(db_session, monkeypatch):
    """模型思考期间用户改了星级：旧判档不许覆盖新编辑。"""
    question = await _make_question(db_session, '判档期间被改过')
    reply = {'items': [{'id': question.id, 'b': 3, 'c': 2, 'd': 1, 'e': 1,
                        'knowledge_points': 3, 'cross_module': True, 'basis': '构造 + 分类讨论'}]}

    class ManualEditDuringThink(FakeClient):
        async def chat(self, *args, **kwargs):
            question.difficulty = 5          # 用户在模型思考期间手动改了星级
            await db_session.flush()
            return await super().chat(*args, **kwargs)

    _patch_client(monkeypatch, ManualEditDuringThink(reply))
    _use_current_session(monkeypatch, db_session)

    decision = await svc.judge_one(question.id)

    assert decision is None, '判档期间题目变了，这次结论必须丢弃'
    assert (await db_session.get(Question, question.id)).difficulty == 5, '人工星级不能被旧判档覆盖'


async def test_judge_one_still_writes_when_the_question_did_not_change(db_session, monkeypatch):
    """没被改动时判档照常回写，守卫不能把正常路径一起挡掉。"""
    question = await _make_question(db_session, '判档期间没变')
    _patch_client(monkeypatch, FakeClient({'items': [
        {'id': question.id, 'b': 1, 'c': 1, 'd': 0, 'e': 0, 'knowledge_points': 1}]}))
    _use_current_session(monkeypatch, db_session)

    decision = await svc.judge_one(question.id)

    assert decision is not None and decision.stars == 2
    assert (await db_session.get(Question, question.id)).difficulty == 2


async def test_schedule_respects_the_switch(monkeypatch):
    from app.config import settings
    created = []
    monkeypatch.setattr(svc.asyncio, 'create_task',
                        lambda coro: created.append(coro) or asyncio.ensure_future(coro))
    monkeypatch.setattr(settings, 'DIFFICULTY_AUTO_JUDGE', False)
    svc.schedule(123)
    assert created == [], '关掉开关时不得发起判档'

    monkeypatch.setattr(settings, 'DIFFICULTY_AUTO_JUDGE', True)
    svc.schedule(456)
    assert created, '开关打开时应发起后台任务'
