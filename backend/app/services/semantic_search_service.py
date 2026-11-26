"""Bounded paged search, progressive indexing and one scoring scale."""
from __future__ import annotations

import asyncio
import hashlib
import heapq
import json
import time

from loguru import logger
from sqlalchemy.exc import OperationalError

from app.database_errors import is_database_busy
from app.exceptions import ServiceUnavailableError
from app.repositories.question_repo import QuestionRepo
from app.services.embedding_index import EmbeddingIndex, IndexUnavailable
from app.services.embedding_service import EmbeddingService
from app.services.embedding_vectors import embedding_batch_limit

MAX_QUESTIONS = 50000
MAX_SCAN_BYTES = 50 * 1024 * 1024
SEARCH_SECONDS = 20
INFERENCE_SECONDS = 10
MAX_CALLS = 3


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), default=lambda item: item.isoformat(), allow_nan=False).encode()).hexdigest()


def offer(heap, score, row, top_k):
    if score > 0:
        entry = (score, row['question_id'], row)
        if len(heap) < top_k:
            heapq.heappush(heap, entry)
        elif entry[:2] > heap[0][:2]:
            heapq.heapreplace(heap, entry)


class Warmer:
    def __init__(self, service):
        self.service = service
        self.version = service.search_version
        self.identity = digest(service.model_identity)
        self.dimensions = service.model_identity[2]
        self.index = EmbeddingIndex(service.index_path)
        self.token = None
        self.claim_attempted = False
        self.failed = False
        self.disabled = not service.available
        self.calls = 0
        self.deadline = time.monotonic() + INFERENCE_SECONDS
        self.reason = '未配置独立embedding服务' if self.disabled else '索引构建中'

    async def vectors(self, keys, texts, *, query=False):
        if self.disabled:
            return {}
        try:
            found = await self.index.read(keys, self.dimensions)
            missing = [(key, text) for key, text in zip(keys, texts) if key not in found]
            if missing and not self.claim_attempted:
                self.claim_attempted = True
                self.token = await self.index.claim(self.identity)
            while missing and self.token and self.calls < MAX_CALLS and not self.failed:
                remaining = self.deadline - time.monotonic()
                if remaining <= 0:
                    break
                batch = []
                chars = 0
                # Skip oversized inputs without dropping them from keyword scan.
                while missing and len(batch) < embedding_batch_limit(self.dimensions):
                    key, text = missing[0]
                    if len(text) > 2000 or not text.strip():
                        self.reason = '部分文本超过嵌入预算或为空'
                        missing.pop(0)
                        continue
                    if chars + len(text) > 16000:
                        break
                    missing.pop(0)
                    batch.append((key, text)); chars += len(text)
                if not batch:
                    break
                self.calls += 1
                try:
                    async with asyncio.timeout(remaining):
                        values = await self.service.embed_batch([text for _, text in batch])
                except TimeoutError:
                    values = None
                if values is None:
                    self.failed = True
                    self.reason = '嵌入服务失败或超时'
                    break
                if self.version != self.service.search_version:
                    self.disabled = True
                    self.reason = '题目或模型已变化'
                    return {}
                entries = {key: value for (key, _), value in zip(batch, values)}
                if not await self.index.put(self.identity, self.token, entries, self.dimensions,
                                            ttl=86400 if query else 7 * 86400):
                    self.disabled = True
                    self.reason = '索引处理权已失效'
                    return {}
                found.update(entries)
            return found
        except IndexUnavailable:
            self.failed = True
            self.disabled = True
            self.reason = '向量索引暂不可用'
            logger.warning('Embedding index unavailable; keyword fallback')
            return {}

    async def close(self):
        if self.token:
            try:
                await self.index.release(self.identity, self.token, failed=self.failed)
            except IndexUnavailable:
                logger.warning('Embedding lease release deferred to expiry')


async def search_questions(factory, service, body):
    warmer = Warmer(service)
    try:
        async with asyncio.timeout(SEARCH_SECONDS):
            query_key = digest([warmer.identity, 'query-v1', body.query])
            query = None
            queried = False
            use_ai = False
            keyword_heap, vector_heap = [], []
            after_id = count = byte_count = 0
            repo = QuestionRepo()
            while True:
                async with factory() as db:
                    questions = await repo.get_search_page(db, after_id=after_id, subject_id=body.subject_id,
                        qtype=body.type, difficulty=body.difficulty, tag_ids=body.tag_ids, answer_status=body.answer_status)
                    page = [(q.id, q.content, q.type, q.difficulty, q.content_hash,
                        f'{q.content} {q.get_answer_display()}', digest(q.dict()),
                        q.subject_id, q.answer_status, q.images or []) for q in questions]
                if not page:
                    break
                count += len(page)
                byte_count += sum(len(item[5].encode('utf-8')) for item in page)
                if count > MAX_QUESTIONS or byte_count > MAX_SCAN_BYTES:
                    raise ServiceUnavailableError('搜索扫描超过预算，请缩小科目或题型范围')
                if not queried:
                    query_vectors = await warmer.vectors([query_key], [body.query], query=True)
                    query = query_vectors.get(query_key)
                    use_ai = query is not None
                    queried = True
                after_id = page[-1][0]
                keys = [digest([warmer.identity, 'question-v1', item[0], item[6], item[5]]) for item in page]
                vectors = await warmer.vectors(keys, [item[5] for item in page]) if query is not None else {}
                for item, key in zip(page, keys):
                    qid, content, qtype, difficulty, content_hash, text, _, subject_id, answer_status, images = item
                    row = dict(question_id=qid, content=content[:150], type=qtype, difficulty=difficulty,
                        content_hash=content_hash, subject_id=subject_id, answer_status=answer_status, images=images)
                    offer(keyword_heap, EmbeddingService.keyword_score(body.query, text), row, body.top_k)
                    if query is not None and key in vectors:
                        offer(vector_heap, EmbeddingService.cosine_similarity(query, vectors[key]), row, body.top_k)
                    else:
                        use_ai = False
            if count == 0:
                return [], '没有匹配的候选题目'
            use_ai = use_ai and not warmer.disabled and warmer.version == service.search_version
            heap = vector_heap if use_ai else keyword_heap
            results = [dict(row, score=round(score, 3)) for score, _, row in sorted(heap, key=lambda item: item[:2], reverse=True)]
            async with factory() as db:
                tags = await repo.get_search_tags(db, [row['question_id'] for row in results])
            for row in results:
                row['tags'] = tags[row['question_id']]
            return results, '语义向量搜索' if use_ai else f'关键词搜索（{warmer.reason}）'
    except TimeoutError:
        raise ServiceUnavailableError('搜索超过总时限，请缩小查询范围') from None
    except OperationalError as error:
        if is_database_busy(error):
            raise ServiceUnavailableError('数据库繁忙，请稍后重试搜索') from None
        raise
    finally:
        await warmer.close()
