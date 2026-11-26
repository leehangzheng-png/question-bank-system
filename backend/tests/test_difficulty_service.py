"""难度判档编排：模型只给维度分，档位/星级由程序算，落表并回写 questions.difficulty。"""
import json

import pytest
import sqlalchemy as sa

from app.models.difficulty_assessment import DifficultyAssessment
from app.models.question import Question
from app.models.subject import Subject
from app.services import difficulty_service as svc
from app.services.difficulty_rubric import RubricError


class FakeClient:
    """假装是 LLMClient：记录收到的 prompt，返回预设 JSON。"""

    def __init__(self, payload: str | dict):
        self.payload = json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else payload
        self.prompts: list[str] = []

    async def chat(self, prompt, *, system_prompt=None, temperature=0.0, max_tokens=0, timeout=0.0):
        self.prompts.append(prompt)
        return self.payload


def _question(qid: int, content: str = '计算 $1+1$', difficulty: int = 3, qtype: int = 4) -> Question:
    return Question(id=qid, type=qtype, subject_id=1, difficulty=difficulty, content=content,
                    options=None, answer='2', answer_status='confirmed', images=[])


async def test_judge_group_returns_scores_for_every_question():
    client = FakeClient({'items': [
        {'id': 1, 'b': 1, 'c': 1, 'd': 1, 'e': 0, 'knowledge_points': 2, 'cross_module': False},
        {'id': 2, 'b': 3, 'c': 2, 'd': 1, 'e': 1, 'knowledge_points': 4, 'cross_module': True},
    ]})
    result = await svc.judge_group(client, [_question(1), _question(2)])
    assert {a.qid for a in result} == {1, 2}
    assert 'id=1' in client.prompts[0] and 'id=2' in client.prompts[0]


async def test_a_single_bad_item_fails_the_whole_group():
    client = FakeClient({'items': [{'id': 1, 'b': 9, 'c': 1, 'd': 0, 'e': 0, 'knowledge_points': 1}]})
    with pytest.raises(RubricError):
        await svc.judge_group(client, [_question(1)])


async def test_save_writes_the_row_and_moves_the_question_to_the_star_level(db_session):
    subject = Subject(name='判档测试科目')
    db_session.add(subject)
    await db_session.flush()
    question = _question(101, difficulty=3)
    question.subject_id = subject.id
    db_session.add(question)
    await db_session.flush()

    client = FakeClient({'items': [
        {'id': 101, 'b': 2, 'c': 1, 'd': 1, 'e': 0, 'knowledge_points': 2,
         'cross_module': False, 'basis': '两步推理 + 一次转化'}]})
    assessment = (await svc.judge_group(client, [question]))[0]
    decision = await svc.save(db_session, question, assessment, model='deepseek-chat')

    assert (decision.total, decision.level, decision.stars) == (4, '提升', 3)
    assert question.difficulty == 3  # 提升=中等=3 星
    row = (await db_session.execute(sa.select(DifficultyAssessment))).scalar_one()
    assert (row.b, row.c, row.d, row.e, row.total) == (2, 1, 1, 0, 4)
    assert (row.level, row.stars, row.k_floor, row.old_difficulty) == ('提升', 3, 'K1', 3)
    assert row.skipped is None and row.basis


async def test_rerun_updates_the_row_and_keeps_the_original_difficulty(db_session):
    subject = Subject(name='判档复用科目')
    db_session.add(subject)
    await db_session.flush()
    question = _question(102, difficulty=1)
    question.subject_id = subject.id
    db_session.add(question)
    await db_session.flush()

    first = await svc.save(db_session, question, _assessment(102, b=0, c=0, d=0, e=0, knowledge_points=1))
    assert (first.level, question.difficulty) == ('基础', 2)
    second = await svc.save(db_session, question, _assessment(102, b=3, c=3, d=1, e=1, knowledge_points=4))
    assert (second.level, question.difficulty) == ('拔高', 5)

    rows = (await db_session.execute(sa.select(DifficultyAssessment))).scalars().all()
    assert len(rows) == 1, '同一题只保留一行判档'
    assert rows[0].old_difficulty == 1, '旧难度只在第一次判档时记下'


async def test_skipped_question_keeps_its_stars_and_records_the_reason(db_session):
    subject = Subject(name='判档跳过科目')
    db_session.add(subject)
    await db_session.flush()
    question = _question(103, difficulty=4)
    question.subject_id = subject.id
    db_session.add(question)
    await db_session.flush()

    decision = await svc.save(db_session, question, svc.Assessment(
        qid=103, b=0, c=0, d=0, e=0, knowledge_points=0, skip_reason='缺少选项图，无法确认完整'))
    assert decision is None
    assert question.difficulty == 4, '判不了档的题不许改星级'
    row = (await db_session.execute(sa.select(DifficultyAssessment))).scalar_one()
    assert row.skipped and row.level is None


def _assessment(qid: int, **over):
    values = dict(qid=qid, b=1, c=1, d=0, e=0, knowledge_points=1, cross_module=False)
    values.update(over)
    return svc.Assessment(**values)
