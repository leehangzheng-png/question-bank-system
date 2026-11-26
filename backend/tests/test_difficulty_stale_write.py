"""判档结论的过期判定：快照必须覆盖模型的真实输入，回写必须与判定同一条语句。

F02：`source_hash` 原先不含 `explanation`，且用 `answer_review_original or answer`，
所以「只改解析」「改过答案但保留 review_original」两种编辑都能让旧判档通过校验；
另外「先比对再写」中间有窗口（写判档行之前还能插一次人工改星级）。
"""
import pytest
from sqlalchemy import select

from app.models.difficulty_assessment import DifficultyAssessment
from app.models.question import Question
from app.services import difficulty_service as svc
from tests.test_difficulty_auto import (
    FakeClient,
    _make_question,
    _patch_client,
    _use_current_session,
)

REPLY = {'items': [{'id': None, 'b': 1, 'c': 1, 'd': 0, 'e': 0, 'knowledge_points': 1}]}


def _reply(question_id: int) -> dict:
    return {'items': [dict(REPLY['items'][0], id=question_id)]}


async def _assessment_exists(db_session, question_id: int) -> bool:
    return await db_session.scalar(
        select(DifficultyAssessment.id).where(DifficultyAssessment.question_id == question_id)) is not None


async def test_verdict_is_dropped_when_only_the_explanation_changed(db_session, monkeypatch):
    """模型输入里有解析，所以解析变了旧判档就不成立。"""
    question = await _make_question(db_session, '只改解析')
    reply = _reply(question.id)

    class ExplanationEditDuringThink(FakeClient):
        async def chat(self, *args, **kwargs):
            question.explanation = '新解析：要分类讨论'
            await db_session.flush()
            return await super().chat(*args, **kwargs)

    _patch_client(monkeypatch, ExplanationEditDuringThink(reply))
    _use_current_session(monkeypatch, db_session)

    decision = await svc.judge_one(question.id)

    assert decision is None, '解析改了，旧判档不能落地'
    assert (await db_session.get(Question, question.id)).difficulty == 3
    assert not await _assessment_exists(db_session, question.id), '被丢弃的结论不许留判档行'


async def test_verdict_is_dropped_when_the_current_answer_changed(db_session, monkeypatch):
    """未知答案经 API 修复后 answer_review_original 仍在，它不能遮住当前 answer。"""
    question = await _make_question(db_session, '答案修过又改')
    question.answer = 'A'
    question.answer_review_original = 'unknown'
    await db_session.flush()
    reply = _reply(question.id)

    class AnswerEditDuringThink(FakeClient):
        async def chat(self, *args, **kwargs):
            question.answer = 'B'
            await db_session.flush()
            return await super().chat(*args, **kwargs)

    _patch_client(monkeypatch, AnswerEditDuringThink(reply))
    _use_current_session(monkeypatch, db_session)

    decision = await svc.judge_one(question.id)

    assert decision is None, '当前答案变了，旧判档不能落地'
    assert (await db_session.get(Question, question.id)).difficulty == 3
    assert not await _assessment_exists(db_session, question.id)


async def test_conditional_write_rejects_a_row_changed_after_the_snapshot(db_session):
    """守卫与写入是同一条 UPDATE：快照取完之后被改过，rowcount 就是 0。"""
    question = await _make_question(db_session, '快照之后的改动')
    assessment = (await svc.judge_group(FakeClient(_reply(question.id)), [question]))[0]
    snapshot = svc.input_snapshot(question)

    question.difficulty = 5          # 快照之后、回写之前的人工修改
    await db_session.flush()

    decision = await svc.save(db_session, question, assessment, expect=snapshot)

    assert decision is None
    assert (await db_session.get(Question, question.id)).difficulty == 5
    assert not await _assessment_exists(db_session, question.id)


async def test_conditional_write_persists_when_the_snapshot_still_matches(db_session):
    """守卫不能把正常回写一起挡掉。"""
    question = await _make_question(db_session, '快照仍然一致')
    assessment = (await svc.judge_group(FakeClient(_reply(question.id)), [question]))[0]
    snapshot = svc.input_snapshot(question)

    decision = await svc.save(db_session, question, assessment, expect=snapshot)

    assert decision is not None and decision.stars == 2
    assert (await db_session.get(Question, question.id)).difficulty == 2
    stored = await db_session.scalar(
        select(DifficultyAssessment).where(DifficultyAssessment.question_id == question.id))
    assert stored is not None and stored.source_hash == snapshot.hash, \
        '判档行要记下模型输入的快照指纹，离线工具才能判断是否过期'
