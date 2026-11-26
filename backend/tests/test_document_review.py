"""Exercise persistent document-review edits and real confirmation transactions."""
import asyncio
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import pytest
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from app.api import imports as api
from app.services import document_review as dr
from app.models.smart_doc_session import SmartDocSession
from app.models.question import Question
from app.models.import_record import ImportRecord
from app.exceptions import BadRequestError,NotFoundError
from tests.test_smart_doc_commit_integrity import smart_doc_env,_owner,PNG

async def seed(env):
 maker,root,prepare=env;sid=uuid4().hex
 await prepare(sid)
 async with maker() as db:
  row=await db.get(SmartDocSession,sid)
  row.questions=[{'index':i,'type':1,'difficulty':3,'content_full':f'第{i}题 {{{{img:0}}}}',
    'content':f'第{i}题','options':['A. 甲','B. 乙','C. 丙'],'answer':'','explanation':'','uncertain':True}
    for i in (1,2)]
  row.image_urls=[f'/uploads/smart_doc/{sid}/img_0.png'];row.image_count=1
  await db.commit()
 return sid

async def draft(sid):return (await api.get_document_draft(sid,_owner())).data

async def save(sid,state,index=1,**changes):
 q=state['questions'][index-1]
 fields={k:q.get(k) for k in ('type','difficulty','content_full','options','answer','explanation')}
 fields.update(changes)
 return (await api.save_document_draft(sid,api.DocumentDraftSaveRequest(
  version=state['version'],index=index,**fields),_owner())).data

async def review(sid,state,index=1):
 return (await api.review_document_question(sid,api.DocumentDraftReviewRequest(
  version=state['version'],index=index),_owner())).data

def confirm(sid,state,indices,request_id=None):
 return api.SmartDocConfirmRequest(session_id=sid,selected_indices=indices,subject_id=1,
  review_version=state['version'],request_id=request_id or uuid4().hex)

async def test_machine_prereview_keeps_ttl_while_a_human_save_starts_retention(smart_doc_env):
 # 机器预核验绝不能启动 24 小时保留：全量批次里那会把 50 个暂存会话名额占一整天，
 # 正是 P3 全量跑 80 份失败的第二半根因。真人保存才按使用手册保留至少 24 小时。
 sid=await seed(smart_doc_env);maker,root,_=smart_doc_env
 async with maker() as db:
  row=await db.get(SmartDocSession,sid)
  # JSON 列必须整体重绑才会被 SQLAlchemy 视为脏数据，就地改内层 dict 不会 flush。
  row.questions=[dict(q,answer='A',uncertain=False) for q in row.questions]
  flag_modified(row,'questions')
  created=row.created_at;ttl_expiry=row.expires_at
  await db.commit()
 state=await draft(sid)
 async with maker() as db:
  row=await db.get(SmartDocSession,sid)
  await dr.change(db,row,dr.DocumentDraftReviewRequest(version=state['version'],index=1),
   mark_reviewed=True,reviewed_by='batch:deadbeef')
 async with maker() as db:
  row=await db.get(SmartDocSession,sid)
  assert row.expires_at==ttl_expiry, '机器预核验不得把到期时间推到 24 小时'
  assert not (row.review_state or {}).get('retention_started')
 state=await draft(sid)
 assert state['questions'][0]['answer_status']=='reviewed'
 state=await save(sid,state,answer='A')
 async with maker() as db:
  row=await db.get(SmartDocSession,sid)
  assert row.expires_at>=created+timedelta(hours=24), '真人保存必须启动 24 小时保留'
  assert (row.review_state or {}).get('retention_started') is True

async def test_edit_review_partial_confirm_reopen_and_retry_preserve_pixels(smart_doc_env):
 sid=await seed(smart_doc_env);maker,root,_=smart_doc_env
 state=await draft(sid);assert state['questions'][0]['answer_status']=='missing'
 state=await save(sid,state,answer='C',content_full='人工修正 {{img:0}}')
 assert state['questions'][0]['answer_status']=='pending'
 assert (await draft(sid))['questions'][0]['content_full']=='人工修正 {{img:0}}'
 state=await review(sid,state)
 assert state['questions'][0]['answer_status']=='reviewed'
 body=confirm(sid,state,[1]);first=await api.smart_doc_confirm(body,_owner())
 again=await api.smart_doc_confirm(body,_owner())
 assert first.data.import_id==again.data.import_id
 state=await draft(sid);assert state['status']=='ready'
 assert state['questions'][0]['imported'] is True
 assert state['questions'][1]['answer_status']=='missing'
 assert (root/'smart_doc'/sid/'img_0.png').read_bytes()==PNG
 async with maker() as db:
  row=await db.get(SmartDocSession,sid);assert row.questions[0]['answer']==''
  question=(await db.execute(select(Question))).scalar_one()
  assert question.answer=='C' and question.content=='人工修正 {{img:0}}'
  assert (root/question.images[0]).read_bytes()==PNG
 state=await save(sid,state,index=2,answer='B');state=await review(sid,state,index=2)
 await api.smart_doc_confirm(confirm(sid,state,[2]),_owner())
 assert (await draft(sid))['status']=='completed'
 assert not (root/'smart_doc'/sid).exists()
 async with maker() as db:
  assert len((await db.execute(select(Question))).scalars().all())==2
  assert len((await db.execute(select(ImportRecord))).scalars().all())==2

async def test_content_change_invalidates_review_and_stale_write_is_atomic(smart_doc_env):
 sid=await seed(smart_doc_env);s=await save(sid,await draft(sid),answer='A');s=await review(sid,s)
 old=deepcopy(s);s=await save(sid,s,options=['A. 修改甲','B. 乙','C. 丙'])
 assert s['questions'][0]['answer_status']=='pending'
 with pytest.raises(BadRequestError,match='版本'):await save(sid,old,answer='B')
 with pytest.raises(BadRequestError,match='审核|核验'):await api.smart_doc_confirm(confirm(sid,s,[1]),_owner())
 assert (await draft(sid))['questions'][0]['answer']=='A'

@pytest.mark.parametrize('change',[{'answer':'D'},{'content_full':'移除原图'},
 {'content_full':'跨题 {{img:99}}'},{'options':['A.','B. 乙','C. 丙']}])
async def test_invalid_edit_does_not_change_draft(smart_doc_env,change):
 sid=await seed(smart_doc_env);s=await draft(sid)
 with pytest.raises(BadRequestError):await save(sid,s,**change)
 assert (await draft(sid))['version']==s['version']

async def test_empty_answer_cannot_be_reviewed_or_published(smart_doc_env):
 sid=await seed(smart_doc_env);s=await draft(sid)
 with pytest.raises(BadRequestError,match='答案'):await review(sid,s)
 with pytest.raises(BadRequestError):await api.smart_doc_confirm(confirm(sid,s,[1]),_owner())

async def test_old_confirm_cannot_bypass_edited_draft(smart_doc_env):
 sid=await seed(smart_doc_env);s=await save(sid,await draft(sid),answer='A');await review(sid,s)
 with pytest.raises(BadRequestError,match='审核|版本'):
  await api.smart_doc_confirm(api.SmartDocConfirmRequest(session_id=sid,selected_indices=[1]),_owner())

async def test_owner_expiry_and_imported_question_are_protected(smart_doc_env):
 sid=await seed(smart_doc_env);s=await draft(sid)
 other=_owner();other.id=10
 with pytest.raises(NotFoundError):await api.get_document_draft(sid,other)
 s=await save(sid,s,answer='A');s=await review(sid,s)
 await api.smart_doc_confirm(confirm(sid,s,[1]),_owner())
 s=await draft(sid)
 with pytest.raises(BadRequestError):await save(sid,s,answer='B')
 maker,_,_=smart_doc_env
 async with maker() as db:
  row=await db.get(SmartDocSession,sid);row.expires_at=datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(seconds=1)
  await db.commit()
 assert (await draft(sid))['status']=='expired'
 with pytest.raises(BadRequestError):await save(sid,s,index=2,answer='B')

async def test_same_request_id_with_different_parameters_rejected(smart_doc_env):
 sid=await seed(smart_doc_env);s=await save(sid,await draft(sid),answer='A');s=await review(sid,s)
 body=confirm(sid,s,[1]);await api.smart_doc_confirm(body,_owner())
 with pytest.raises(BadRequestError):await api.smart_doc_confirm(body.model_copy(update={'selected_indices':[2]}),_owner())

async def test_two_concurrent_review_writes_only_one_wins(smart_doc_env):
 sid=await seed(smart_doc_env);s=await draft(sid)
 outcomes=await asyncio.gather(save(sid,s,answer='A'),save(sid,s,answer='B'),return_exceptions=True)
 assert sum(isinstance(x,dict) for x in outcomes)==1
 assert sum(isinstance(x,BadRequestError) for x in outcomes)==1

async def test_legacy_confirmation_cannot_claim_after_review_was_saved(smart_doc_env,monkeypatch):
 sid=await seed(smart_doc_env);maker,root,_=smart_doc_env
 async with maker() as db:
  row=await db.get(SmartDocSession,sid)
  row.questions=[{**q,'answer':'A','uncertain':False} for q in row.questions]
  row.review_state={}
  await db.commit()
 original=api.resolve_import_targets;entered=asyncio.Event();release=asyncio.Event()
 async def held(*args,**kwargs):
  if not entered.is_set():entered.set();await asyncio.wait_for(release.wait(),5)
  return await original(*args,**kwargs)
 monkeypatch.setattr(api,'resolve_import_targets',held)
 task=asyncio.create_task(api.smart_doc_confirm(api.SmartDocConfirmRequest(
  session_id=sid,selected_indices=[1],subject_id=1),_owner()))
 await asyncio.wait_for(entered.wait(),5)
 try:
  s=await save(sid,await draft(sid),answer='C');await review(sid,s)
 finally:release.set()
 with pytest.raises(BadRequestError,match='版本|审核'):await task
 state=await draft(sid)
 assert state['status']=='ready' and state['questions'][0]['answer']=='C'
 assert state['questions'][0]['answer_status']=='reviewed'
 assert (root/'smart_doc'/sid/'img_0.png').read_bytes()==PNG
 async with maker() as db:
  assert not (await db.execute(select(Question))).scalars().all()
  assert not (await db.execute(select(ImportRecord))).scalars().all()

async def test_saved_review_gets_fixed_day_retention_without_indefinite_extension(smart_doc_env):
 sid=await seed(smart_doc_env);s=await save(sid,await draft(sid),answer='A')
 first=datetime.fromisoformat(s['expires_at'].replace('Z','+00:00'))
 assert first>datetime.now(timezone.utc)+timedelta(hours=23)
 s=await review(sid,s)
 assert datetime.fromisoformat(s['expires_at'].replace('Z','+00:00'))==first

async def test_expired_confirm_lease_can_retry_same_batch_without_duplicate(smart_doc_env):
 from app.services.document_review import batch_parameters
 sid=await seed(smart_doc_env);maker,root,_=smart_doc_env
 s=await save(sid,await draft(sid),answer='C');s=await review(sid,s)
 body=confirm(sid,s,[1]);now=datetime.now(timezone.utc).replace(tzinfo=None)
 async with maker() as db:
  row=await db.get(SmartDocSession,sid)
  row.status='confirming';row.claim_id=uuid4().hex;row.lease_until=now+timedelta(minutes=1)
  row.selected_indices=[1];row.subject_id=1;row.tag_ids=[]
  state=deepcopy(row.review_state)
  state['batches']={body.request_id:{'status':'confirming','parameters':batch_parameters(body)}}
  row.review_state=state;await db.commit()
 assert (await draft(sid))['retry_allowed'] is False
 with pytest.raises(BadRequestError):await api.smart_doc_confirm(body,_owner())
 async with maker() as db:
  row=await db.get(SmartDocSession,sid);row.lease_until=now-timedelta(seconds=1);await db.commit()
 recovered=await draft(sid)
 assert recovered['status']=='confirming' and recovered['retry_allowed'] is True
 first=await api.smart_doc_confirm(body,_owner());again=await api.smart_doc_confirm(body,_owner())
 assert first.data.import_id==again.data.import_id
 assert (await draft(sid))['remaining']==1
 assert (root/'smart_doc'/sid/'img_0.png').read_bytes()==PNG
 async with maker() as db:
  assert len((await db.execute(select(Question))).scalars().all())==1
  assert len((await db.execute(select(ImportRecord))).scalars().all())==1

@pytest.mark.parametrize('kind,answer,options,expected',[
 (1,'B',['甲','乙'],'B'),(2,'A,C',['甲','乙','丙'],['A','C']),
 (3,False,None,False),(4,'证明过程',None,'证明过程'),(5,'-2',None,'-2')])
async def test_five_answer_types_review_and_write_normalized(smart_doc_env,kind,answer,options,expected):
 sid=await seed(smart_doc_env);s=await draft(sid)
 s=await save(sid,s,type=kind,options=options,answer=answer);s=await review(sid,s)
 await api.smart_doc_confirm(confirm(sid,s,[1]),_owner())
 async with smart_doc_env[0]() as db:
  question=(await db.execute(select(Question))).scalar_one();assert question.answer==expected

async def test_concurrent_confirm_blocks_edits_and_writes_one_batch(smart_doc_env,monkeypatch):
 from app.services import backup_service as backup
 sid=await seed(smart_doc_env);s=await save(sid,await draft(sid),answer='A');s=await review(sid,s)
 body=confirm(sid,s,[1]);entered=asyncio.Event();release=asyncio.Event()
 async def hold(**kwargs):entered.set();await asyncio.wait_for(release.wait(),5)
 monkeypatch.setattr(backup.backup_service,'create',hold)
 task=asyncio.create_task(api.smart_doc_confirm(body,_owner()))
 await asyncio.wait_for(entered.wait(),5)
 try:
  with pytest.raises(BadRequestError):await save(sid,s,index=2,answer='B')
  with pytest.raises(BadRequestError):await api.cancel_smart_doc_import(sid,_owner())
  outcomes=await asyncio.gather(*(api.smart_doc_confirm(body,_owner()) for _ in range(5)),return_exceptions=True)
  assert all(isinstance(x,BadRequestError) for x in outcomes)
 finally:release.set()
 await task
 assert (await draft(sid))['remaining']==1
 async with smart_doc_env[0]() as db:
  assert len((await db.execute(select(Question))).scalars().all())==1

@pytest.mark.parametrize('after_commit',[False,True])
async def test_batch_receipt_and_imported_indices_are_atomic_on_commit_failure(smart_doc_env,monkeypatch,after_commit):
 from sqlalchemy.ext.asyncio import AsyncSession,async_sessionmaker
 import app.database as database
 sid=await seed(smart_doc_env);s=await save(sid,await draft(sid),answer='A');s=await review(sid,s)
 maker,root,_=smart_doc_env;body=confirm(sid,s,[1])
 class FaultSession(AsyncSession):
  async def commit(self):
   is_import=any(isinstance(o,ImportRecord) for o in self.identity_map.values())
   if is_import and not after_commit:raise RuntimeError('test commit rejected')
   await super().commit()
   if is_import:raise RuntimeError('test response lost')
 monkeypatch.setattr(database,'async_session_factory',async_sessionmaker(maker.kw['bind'],class_=FaultSession,expire_on_commit=False))
 if after_commit:
  response=await api.smart_doc_confirm(body,_owner());assert response.data.success==1
 else:
  with pytest.raises(RuntimeError,match='rejected'):await api.smart_doc_confirm(body,_owner())
 monkeypatch.setattr(database,'async_session_factory',maker)
 current=await draft(sid)
 assert current['questions'][0]['imported']==after_commit
 assert current['version']==s['version']+int(after_commit)
 assert (root/'smart_doc'/sid/'img_0.png').read_bytes()==PNG
 async with maker() as db:
  assert len((await db.execute(select(Question))).scalars().all())==int(after_commit)
 retry=await api.smart_doc_confirm(body,_owner());assert retry.data.success==1
 assert (await draft(sid))['remaining']==1

@pytest.mark.parametrize('prefix',['/api','/api/v1'])
@pytest.mark.parametrize('operation',['read','save','review'])
async def test_review_routes_reject_anonymous_and_forged_admin(client,db_session,prefix,operation):
 from app.models.user import User
 from app.services.auth_service import create_access_token
 user=User(username='review-reader',password_hash='unused',role='user');db_session.add(user);await db_session.flush()
 headers={'Authorization':'Bearer '+create_access_token({'sub':user.username,'role':'admin'})}
 sid='b'*32;base=f'{prefix}/imports/smart-doc/{sid}/draft'
 method,path,payload={
  'read':('GET',base,None),
  'save':('PUT',base,dict(version=1,index=1,type=3,difficulty=3,content_full='题目',answer=False)),
  'review':('POST',base+'/review',dict(version=1,index=1)),
 }[operation]
 assert (await client.request(method,path,json=payload)).status_code==401
 assert (await client.request(method,path,json=payload,headers=headers)).status_code==403


def base_row():
 return {'type':1,'difficulty':3,'content_full':'题干','options':['A. 甲','B. 乙'],'answer':'A','explanation':''}

def test_validate_edit_rejects_non_string_options():
 # 预览判据与草稿校验必须同宽：int 选项不得逃过，也不得抛 TypeError
 with pytest.raises(BadRequestError,match='选择题需要2至8个完整选项'):
  dr.validate_edit(base_row(),{'options':[1,2]})

def test_validate_edit_rejects_choice_without_options():
 with pytest.raises(BadRequestError,match='选择题需要2至8个完整选项'):
  dr.validate_edit(base_row(),{'options':None})

def test_validate_edit_rejects_blank_option_text():
 with pytest.raises(BadRequestError,match='选择题需要2至8个完整选项'):
  dr.validate_edit(base_row(),{'options':['A. 甲','B.   ','C. 丙']})

def test_validate_edit_accepts_complete_options():
 saved=dr.validate_edit(base_row(),{'options':['A. 甲','B. 乙','C. 丙']})
 assert saved['options']==['A. 甲','B. 乙','C. 丙']

def test_validate_edit_still_rejects_options_on_non_choice():
 source=dict(base_row(),type=4,options=None)
 with pytest.raises(BadRequestError,match='非选择题不能包含选择选项'):
  dr.validate_edit(source,{'options':['A. 甲','B. 乙']})
