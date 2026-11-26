"""Persistent, versioned human review over an immutable document snapshot."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import hashlib,json,re
from typing import Any
from pydantic import BaseModel,ConfigDict,Field,ValidationError
from sqlalchemy import update
from app.exceptions import BadRequestError,NotFoundError
from app.models.smart_doc_session import SmartDocSession
from app.schemas.question import QuestionCreate
from app.services.answer_format import has_known_answer
from app.services.solution_sections import split_solution_sections
from app.services.question_image_fields import question_image_texts
from app.services.preview_defects import question_defects

FIELDS=('type','difficulty','content_full','options','answer','explanation')
MARKER=re.compile(r'\{\{img:(\d+)\}\}')
TYPE_NAMES={1:'单选题',2:'多选题',3:'判断题',4:'填空题',5:'简答题'}

class DocumentDraftSaveRequest(BaseModel):
 model_config=ConfigDict(extra='forbid')
 version:int=Field(strict=True,ge=1)
 index:int=Field(strict=True,ge=1)
 type:int=Field(strict=True,ge=1,le=5)
 difficulty:int=Field(strict=True,ge=1,le=5)
 content_full:str=Field(min_length=1,max_length=100000)
 options:list[str]|None=None
 answer:Any=''
 explanation:str|None=Field(default=None,max_length=100000)

class DocumentDraftReviewRequest(BaseModel):
 model_config=ConfigDict(extra='forbid')
 version:int=Field(strict=True,ge=1)
 index:int=Field(strict=True,ge=1)

def now():return datetime.now(timezone.utc).replace(tzinfo=None)

async def owned(db,sid,user):
 row=await db.get(SmartDocSession,sid)
 if row is None or row.user_id!=user.id:raise NotFoundError('文档导入会话不存在')
 return row

def digest(q):
 values={k:q.get(k) for k in FIELDS}
 return hashlib.sha256(json.dumps(values,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def image_indices(q):
 text='\n'.join(question_image_texts(q))
 if '{{img:' in MARKER.sub('',text):raise BadRequestError('图片占位符格式无效')
 return list(dict.fromkeys(int(m) for m in MARKER.findall(text)))

def refs(q):return set(image_indices(q))

def effective(row):
 state=row.review_state or {};edits=state.get('edits',{});imported=state.get('imported',[])
 questions=[]
 for index,source in enumerate(row.questions,1):
  q=deepcopy(source);edit=edits.get(str(index),{})
  q.update({k:deepcopy(edit[k]) for k in FIELDS if k in edit})
  q['content_full']=q.get('content_full',q.get('content',''))
  q.update(index=index,content=q['content_full'][:100],type_name=TYPE_NAMES.get(q['type'],'题目'))
  known=has_known_answer(q.get('answer'),q['type'])
  reviewed=known and edit.get('reviewed_digest')==digest(q)
  q.update(answer_status='reviewed' if reviewed else ('pending' if known else 'missing'),
           uncertain=not reviewed,imported=index in imported)
  q['image_urls']=[row.image_urls[i] for i in image_indices(q) if i<len(row.image_urls)]
  defects=question_defects(q);q['defects']=defects;q['import_blocked']=bool(defects)
  questions.append(q)
 return questions

def snapshot(row):
 qs=effective(row);status=row.status
 used=set().union(*(refs(q) for q in qs))
 if status=='ready' and row.expires_at<=now():status='expired'
 return {'session_id':row.id,'version':row.review_version,'status':status,
         'retry_allowed':status=='confirming' and row.lease_until is not None
                         and row.lease_until<=now() and row.expires_at>now(),
         'expires_at':row.expires_at.isoformat()+'Z','questions':qs,'image_urls':row.image_urls,
         'unassigned_image_urls':[url for i,url in enumerate(row.image_urls) if i not in used],
         'image_count':row.image_count,'filename':row.source_filename,
         'remaining':sum(not q['imported'] for q in qs),
         'reviewed':sum(q['answer_status']=='reviewed' and not q['imported'] for q in qs),
         'blocked_indices':[q['index'] for q in qs if q['import_blocked']],
         'batches':deepcopy((row.review_state or {}).get('batches',{}))}

def writable(row,version,index=None):
 if row.status!='ready' or row.expires_at<=now():raise BadRequestError('会话正在确认、已完成或已过期')
 if row.review_version!=version:raise BadRequestError('审核草稿版本已变化，请重新载入')
 if index is not None:
  if index>len(row.questions):raise BadRequestError('题目序号无效')
  if index in (row.review_state or {}).get('imported',[]):raise BadRequestError('该题已导入，不能再次修改或导入')

def validate_edit(source,values,*,allowed_image_indices=None):
 q=deepcopy(source);q.update(values)
 if not q['content_full'].strip():raise BadRequestError('题目不能为空白')
 options=q.get('options')
 # 先判内容形状：下面的图片引用计算会把 options 拼进文本，非字符串选项会先炸成
 # TypeError，把可解释的缺陷变成 500。
 if question_defects(q):raise BadRequestError('选择题需要2至8个完整选项')
 if q['type'] not in (1,2) and options:
  raise BadRequestError('非选择题不能包含选择选项')
 required=refs(source);actual=refs(q)
 allowed=required if allowed_image_indices is None else allowed_image_indices
 if not required<=actual or not actual<=allowed:
  raise BadRequestError('必须保留本题原有图片引用；新增图片只能选择本会话未归属的源图片')
 if has_known_answer(q.get('answer'),q['type']):
  try:
   normalized=QuestionCreate(type=q['type'],difficulty=q['difficulty'],subject_id=1,
    content=q['content_full'],options=options,answer=q['answer'],explanation=q.get('explanation'))
  except ValidationError as exc:
   raise BadRequestError('; '.join(e['msg'] for e in exc.errors(include_input=False))) from exc
  q['answer']=normalized.answer
 elif q.get('answer') not in (None,'',[]):
  raise BadRequestError('答案格式无效')
 else:q['answer']=''
 return {k:q.get(k) for k in FIELDS}

def validate_document_edit(row,index,values):
 """Keep source ownership immutable; allow claiming or releasing unowned images.

 The session-wide review_version CAS in change() makes concurrent claims exclusive.
 Already imported questions remain in effective() so their images cannot be stolen.
 """
 questions=effective(row)
 used=set().union(*(refs(q) for q in questions))
 allowed=(set(range(len(row.image_urls)))-used)|refs(questions[index-1])
 return validate_edit(row.questions[index-1],values,allowed_image_indices=allowed)

def preview_solution_split(row, body):
 """Validate a proposal without persisting, extending retention or reviewing it."""
 writable(row,body.version,body.index)
 if body.type not in (4,5) or not isinstance(body.answer,str):
  raise BadRequestError('仅填空题和简答题的文字答案支持拆分')
 sections=split_solution_sections(body.answer)
 if sections.ambiguous or not sections.detected or sections.content.strip() or not sections.answer or not sections.explanation:
  raise BadRequestError('请使用以【答案】开头、包含明确解析标题的完整解答；多个答案标题或无效图片标记需人工整理')
 existing=body.explanation or ''
 derived=sections.explanation
 explanation=existing if derived in existing else derived if not existing or existing in derived else existing+'\n\n'+derived
 values=body.model_dump(include=set(FIELDS))
 values.update(answer=sections.answer,explanation=explanation)
 try:
  DocumentDraftSaveRequest.model_validate({**body.model_dump(),**values})
 except ValidationError as exc:
  raise BadRequestError('拆分后的内容超出保存限制，请分段整理后再保存') from exc
 validated=validate_document_edit(row,body.index,values)
 return {'answer':validated['answer'],'explanation':validated['explanation']}

async def change(db,row,body,*,mark_reviewed=False,reviewed_by=None):
 writable(row,body.version,body.index)
 state=deepcopy(row.review_state or {});qs=effective(row);old=qs[body.index-1]
 if mark_reviewed:
  values=validate_document_edit(row,body.index,{k:old.get(k) for k in FIELDS})
  if not has_known_answer(values['answer'],values['type']):raise BadRequestError('请补全答案后再人工核验')
  values['reviewed_digest']=digest(values)
  values['reviewed_at']=now().isoformat()+'Z';values['reviewed_by']=row.user_id if reviewed_by is None else reviewed_by
 else:
  values=validate_document_edit(row,body.index,body.model_dump(include=set(FIELDS)))
  existing=state.get('edits',{}).get(str(body.index),{})
  if digest(values)==digest(old):
   values.update({k:v for k,v in existing.items() if k not in FIELDS})
 state.setdefault('edits',{})[str(body.index)]=values
 expires_at=row.expires_at
 # 24 小时保留是给“真人动过的草稿”用的（使用手册：首次保存后至少 24 小时）。
 # 机器预核验不算：全量批次里每份“部分入库”的草稿都被保留一整天，50 个暂存会话
 # 名额立刻见底——这才是 P3 全量跑 80 份失败的第二半根因。reviewed_by 只有批次
 # 执行器会显式传（batch:<id>），真人路径永远是 None（记成 row.user_id）。
 if not state.get('retention_started') and reviewed_by is None:
  expires_at=max(expires_at,now()+timedelta(hours=24))
  state['retention_started']=True
 updated=await db.execute(update(SmartDocSession).where(SmartDocSession.id==row.id,
  SmartDocSession.user_id==row.user_id,SmartDocSession.status=='ready',
  SmartDocSession.review_version==body.version,SmartDocSession.expires_at>now()).values(
   review_state=state,review_version=body.version+1,expires_at=expires_at))
 if updated.rowcount!=1:raise BadRequestError('审核草稿版本已变化，请重新载入')
 await db.commit();await db.refresh(row)
 return snapshot(row)

def batch_parameters(body):
 return {'version':body.review_version,'indices':body.selected_indices,'subject_id':body.subject_id,'tag_ids':body.tag_ids}

def complete_batch(row,body,claim_id):
 state=deepcopy(row.review_state or {})
 receipt=state['batches'][body.request_id]
 receipt['status']='completed'
 state['imported']=sorted(set(state.get('imported',[]))|set(body.selected_indices))
 return dict(review_state=state,review_version=row.review_version+1,
  status='completed' if len(state['imported'])==len(row.questions) else 'ready',
  lease_until=None,claim_id=None)
