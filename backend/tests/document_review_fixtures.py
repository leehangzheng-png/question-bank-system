"""Use real human-review routes for image/history confirmation regression fixtures."""
from uuid import uuid4
from app.api import imports as api
from tests.test_smart_doc_commit_integrity import _owner

async def reviewed_doc_body(session_id,indices=None,answers=None):
 state=(await api.get_document_draft(session_id,_owner())).data
 selected=indices if indices is not None else [q['index'] for q in state['questions']]
 for index in selected:
  if answers and index in answers:
   q=state['questions'][index-1]
   values={k:q.get(k) for k in ('type','difficulty','content_full','options','answer','explanation')}
   values['answer']=answers[index]
   state=(await api.save_document_draft(session_id,api.DocumentDraftSaveRequest(
    version=state['version'],index=index,**values),_owner())).data
  state=(await api.review_document_question(session_id,api.DocumentDraftReviewRequest(
   version=state['version'],index=index),_owner())).data
 return api.SmartDocConfirmRequest(session_id=session_id,selected_indices=selected,subject_id=1,
  review_version=state['version'],request_id=uuid4().hex)
