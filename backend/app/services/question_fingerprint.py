"""Pure question identity helpers, usable by offline tools without app settings."""
import hashlib
import json
from app.services.answer_format import normalize_and_validate_answer_for_write


def raw_question_hash(content, qtype, options, answer):
    parts = [content or '', str(qtype), json.dumps(options or [], sort_keys=True, ensure_ascii=False),
             json.dumps(answer, sort_keys=True, ensure_ascii=False)]
    return hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()


def canonical_base_hash(content, qtype, options, answer):
    if qtype not in (1, 2, 3, 4, 5) or not isinstance(content, str) or not content.strip():
        raise ValueError('Question identity is incomplete')
    answer = normalize_and_validate_answer_for_write(answer, qtype, options)
    return raw_question_hash(content, qtype, options, answer)


def image_fingerprint(base, image_digests):
    if not image_digests: return base
    payload = json.dumps(['image-v2', base, image_digests], ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()
