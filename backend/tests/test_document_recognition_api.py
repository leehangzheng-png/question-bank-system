"""文档提取来源、逐题公式/图片完整性与OCR人工核验门禁。"""
import io
from unittest.mock import AsyncMock
import pytest
from fastapi import UploadFile
from sqlalchemy import select
from app.api import imports as api
from app.models.smart_doc_session import SmartDocSession
from app.models.question import Question
from app.exceptions import BadRequestError
from app.services.smart_parse_service import SmartParseService, _heuristic_parse
from tests.test_smart_doc_commit_integrity import smart_doc_env, _owner, _valid_upload_bytes
from tests.image_fixtures import make_image


def setup_document(monkeypatch, upload_root, *, ocr=True, damage=None):
    session_id = '7'*32
    directory = upload_root/'smart_doc'/session_id
    directory.mkdir(parents=True)
    for index in range(3):
        (directory/f'img_{index}.png').write_bytes(make_image())
    raw = '【题目1】第一题$\\frac{1}{2}${{img:0}}\n答案：已知\n解析：{{img:1}}\n【题目2】第二题{{img:2}}\n答案：已知'
    metadata = {'method':'local_ocr' if ocr else 'native_word', 'formula_count':1}
    if ocr:
        metadata.update(question_count=2, page_count=2, review_required=True,
                        required_image_indices=[0,1,2],
                        question_image_indices={'1':[0,1],'2':[2]}, warnings=['OCR文字和答案必须人工核验'],
                        source_regions=[{'image_index':0,'number':1,'page':1,'kind':'question'}])
    doc = {'text':raw, 'session_id':session_id, 'image_count':3,
           'image_urls':[f'/uploads/smart_doc/{session_id}/img_{i}.png' for i in range(3)],
           'extraction':metadata}
    monkeypatch.setattr(api.smart_doc_parser,'parse',lambda *_:doc)
    questions = [SmartParseService._to_dict(q,index) for index,q in enumerate(_heuristic_parse(raw))]
    for q in questions:
        q['uncertain']=False
    if damage == 'missing_image':
        questions[0]['explanation']='AI省略原图'
    elif damage == 'wrong_image':
        questions[0]['explanation']='{{img:2}}'
    elif damage == 'missing_formula':
        questions[0]['content_full']='第一题{{img:0}}'
    result = {'questions':questions,'total_count':2,'expected_count':2,'mode':'ai','warning':''}
    monkeypatch.setattr(api.smart_parse_service,'parse',AsyncMock(return_value=result))
    return doc


async def preview():
    return await api.smart_doc_import(UploadFile(filename='样本.docx',file=io.BytesIO(_valid_upload_bytes())),_owner())


@pytest.mark.asyncio
@pytest.mark.parametrize('damage',['missing_image','wrong_image','missing_formula'])
async def test_document_fidelity_falls_back_when_ai_loses_source(smart_doc_env,monkeypatch,damage):
    _, upload_root, _ = smart_doc_env
    doc = setup_document(monkeypatch,upload_root,damage=damage)
    data = (await preview()).data
    assert data['mode'] == 'heuristic'
    assert data['questions'][0]['image_urls'] == doc['image_urls'][:2]
    assert '$\\frac{1}{2}$' in data['questions'][0]['content_full']
    assert '完整性' in data['warning']


@pytest.mark.asyncio
async def test_ocr_guess_cannot_bypass_manual_review(smart_doc_env,monkeypatch):
    maker, upload_root, _ = smart_doc_env
    setup_document(monkeypatch,upload_root)
    data = (await preview()).data
    assert data['extraction']['method'] == 'local_ocr'
    assert data['mode'] == 'ai'
    assert all(q['uncertain'] for q in data['questions'])
    with pytest.raises(BadRequestError,match='人工'):
        await api.smart_doc_confirm(api.SmartDocConfirmRequest(session_id=data['session_id'],selected_indices=[1],subject_id=1),_owner())
    async with maker() as db:
        assert (await db.get(SmartDocSession,data['session_id'])).status=='ready'
        assert (await db.execute(select(Question))).scalars().all()==[]


@pytest.mark.asyncio
async def test_native_word_context_images_are_explicitly_visible(smart_doc_env,monkeypatch):
    _, upload_root, _ = smart_doc_env
    doc = setup_document(monkeypatch,upload_root,ocr=False)
    # 第三张是知识点配图，不能假装归属于某题。
    doc['text']=doc['text'].replace('{{img:2}}','')
    api.smart_parse_service.parse.return_value['questions'][1]['content_full']='第二题'
    data = (await preview()).data
    assert data['unassigned_image_urls'] == [doc['image_urls'][2]]
    assert '未归属' in data['warning']
    assert data['extraction']['formula_count']==1


@pytest.mark.asyncio
async def test_invalid_ocr_source_contract_is_not_persisted(smart_doc_env,monkeypatch):
    maker, upload_root, _ = smart_doc_env
    doc = setup_document(monkeypatch,upload_root)
    doc['extraction']['question_image_indices']['1']=[99]
    with pytest.raises(BadRequestError,match='来源'):
        await preview()
    async with maker() as db:
        assert await db.get(SmartDocSession,doc['session_id']) is None
    assert not (upload_root/'smart_doc'/doc['session_id']).exists()


@pytest.mark.asyncio
async def test_scan_review_is_required_even_if_metadata_flag_missing(smart_doc_env,monkeypatch):
    _,upload_root,_=smart_doc_env
    doc=setup_document(monkeypatch,upload_root)
    doc['extraction'].pop('review_required')
    assert all(q['uncertain'] for q in (await preview()).data['questions'])


@pytest.mark.asyncio
async def test_answer_only_image_is_owned_by_answer_and_requires_manual_review(smart_doc_env,monkeypatch):
    _,upload_root,_=smart_doc_env
    doc=setup_document(monkeypatch,upload_root,ocr=False)
    doc['text']='【题目1】第一题\n答案：{{img:0}}'
    questions=[SmartParseService._to_dict(q,index) for index,q in enumerate(_heuristic_parse(doc['text']))]
    api.smart_parse_service.parse.return_value['questions']=questions
    result = await preview()
    question, = result.data['questions']
    assert question['answer'] == '{{img:0}}'
    assert '{{img:0}}' not in question['content_full']
    assert question['image_urls'] == [doc['image_urls'][0]]
    draft = await api.get_document_draft(doc['session_id'], _owner())
    assert draft.data['questions'][0]['answer_status'] == 'pending'
    assert draft.data['questions'][0]['uncertain'] is True
    from tests.test_document_review import confirm
    with pytest.raises(BadRequestError, match='审核|核验'):
        await api.smart_doc_confirm(confirm(doc['session_id'], draft.data, [1]), _owner())
