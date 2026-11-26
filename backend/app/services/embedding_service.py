"""文本嵌入服务 — 调用 Embedding API（OpenAI 兼容），纯 Python 余弦相似度。

若无 API Key 或调用失败，降级为关键词匹配。
中文关键词匹配基于字符 bigram（空格分词对中文无效）。
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import re
from pathlib import Path

from loguru import logger
from app.services.llm_client import LLMClient, LLMError
from app.services.embedding_vectors import normalized, embedding_batch_limit

from app.config import settings

# 进程内题目向量缓存上限（FIFO 淘汰，防止无界增长）
_CACHE_MAX_SIZE = 2000

# 题目 ID、完整输入摘要、服务端点、模型版本。
_CacheKey = tuple[int, str, str, str, int, str]


class EmbeddingService:
    """文本嵌入 + 相似度计算。"""

    def __init__(self, *, index_path=None) -> None:
        self._api_key = settings.EMBEDDING_API_KEY.get_secret_value()
        self._api_base = settings.EMBEDDING_API_BASE.rstrip("/")
        self._cache_epoch = 0
        self._cache: dict[_CacheKey, list[float]] = {}
        self.index_path = Path(index_path) if index_path is not None else Path(str(settings.sqlite_db_path) + '.embeddings.sqlite3')

    @property
    def available(self) -> bool:
        """是否有 API Key 可用。"""
        return bool(self._api_key and self._api_base and self._model_name())

    @property
    def model_identity(self) -> tuple[str, str, int, str]:
        """向量所属的服务端点和模型，不包含凭据。"""
        return self._api_base.removesuffix("/v1"), self._model_name(), settings.EMBEDDING_DIMENSIONS, hashlib.sha256(self._api_key.encode()).hexdigest()

    @property
    def search_version(self) -> tuple[int, str, str, int, str]:
        """搜索快照的失效代次和模型身份，供跨 await 的调用者核对。"""
        return self._cache_epoch, *self.model_identity

    async def embed(self, text: str) -> list[float] | None:
        """调用 Embedding API 获取文本向量。

        Args:
            text: 待嵌入的文本（超过 2000 字符明确拒绝）

        Returns:
            向量列表，失败返回 None
        """
        vectors = await self.embed_batch([text])
        return vectors[0] if vectors else None

    async def embed_batch(self, texts: list[str]) -> list[list[float]] | None:
        """批量嵌入：一次 HTTP 请求处理多条文本。

        Args:
            texts: 文本列表（每条最多 2000 字符，不截断）

        Returns:
            与输入同序的向量列表，任一批次失败返回 None（由调用方整体降级）。
        """
        if not texts or not self.available or len(texts) > 192 or any(not isinstance(t, str) or len(t) > 2000 for t in texts):
            return None
        batches = []
        for text in texts:
            if not batches or len(batches[-1]) == embedding_batch_limit(settings.EMBEDDING_DIMENSIONS) or sum(map(len, batches[-1])) + len(text) > 16000:
                batches.append([])
            batches[-1].append(text)
        if len(batches) > 3:
            return None
        client = LLMClient(api_key=self._api_key, api_base=self._api_base, model=self._model_name(), provider='openai')
        try:
            async with asyncio.timeout(10):
                vectors = []
                for batch in batches:
                    vectors.extend(await client.embeddings(batch, dimensions=settings.EMBEDDING_DIMENSIONS, timeout=5))
                return vectors
        except (LLMError, TimeoutError):
            logger.warning('Embedding unavailable; using consistent keyword fallback')
            return None

    async def embed_questions(
        self, items: list[tuple[int, str]], *,
        expected_version: tuple | None = None,
    ) -> dict[int, list[float]]:
        """批量嵌入题目文本，优先用缓存，缺失的一次性批量请求。

        Args:
            items: (question_id, 文本) 列表
            expected_version: 调用者在读取候选前捕获的搜索版本；失效则不填缓存。

        Returns:
            {question_id: 向量}，仅包含成功获取的条目。
        """
        if expected_version is not None and expected_version != self.search_version:
            return {}
        epoch = self._cache_epoch
        identity = self.model_identity
        result: dict[int, list[float]] = {}
        missing: list[tuple[_CacheKey, str]] = []

        for qid, text in items:
            key = (qid, hashlib.sha256(text.encode("utf-8")).hexdigest(), *identity)
            if key in self._cache:
                result[qid] = self._cache[key]
            else:
                missing.append((key, text))

        if missing:
            vectors = await self.embed_batch([text for _, text in missing])
            # 写入或模型变化期间的迟到结果不能重建已失效缓存。
            if epoch != self._cache_epoch or identity != self.model_identity:
                return {}
            if vectors:
                for (key, _text), vec in zip(missing, vectors):
                    self._cache_put(key, vec)
                    result[key[0]] = vec

        return result

    def _cache_put(self, key: _CacheKey, vector: list[float]) -> None:
        """写入缓存，超过上限时 FIFO 淘汰。"""
        if len(self._cache) >= _CACHE_MAX_SIZE and key not in self._cache:
            oldest = next(iter(self._cache))
            self._cache.pop(oldest, None)
        self._cache[key] = vector

    def invalidate_question(self, question_id: int) -> None:
        """移除题目所有文本/模型版本的进程内向量。"""
        self._cache_epoch += 1
        for key in list(self._cache):
            if key[0] == question_id:
                self._cache.pop(key, None)

    @staticmethod
    def cosine_similarity(a: list[float], b: list[float]) -> float:
        """纯 Python 余弦相似度（0-1 之间，越高越相似）。"""
        if len(a) != len(b):
            raise ValueError('incomparable embedding dimensions')
        left, right = normalized(a, len(a)), normalized(b, len(a))
        return max(-1.0, min(1.0, math.fsum(x * y for x, y in zip(left, right))))

    @staticmethod
    def keyword_score(query: str, text: str) -> float:
        """关键词匹配分数（无 API 时的降级方案，0-1）。

        对中文按字符 bigram 切分，对拉丁文按空格分词，取命中率。
        """
        query_lower = query.lower()
        text_lower = text.lower()

        units = _tokenize(query_lower)
        if not units:
            return 0.0

        hits = sum(1 for u in units if u in text_lower)
        return hits / len(units)

    @staticmethod
    def _model_name() -> str:
        """获取 embedding 模型名。"""
        return settings.EMBEDDING_MODEL



_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _tokenize(query: str) -> list[str]:
    """查询切分：CJK 字符按 bigram，其余按空格分词（长度 ≥2）。"""
    units: list[str] = []
    for word in query.split():
        if not word:
            continue
        cjk_chars = _CJK_RE.findall(word)
        non_cjk = _CJK_RE.sub(" ", word)
        # 中文 bigram
        for i in range(len(cjk_chars) - 1):
            units.append(cjk_chars[i] + cjk_chars[i + 1])
        if len(cjk_chars) == 1:
            units.append(cjk_chars[0])
        # 拉丁词
        for part in non_cjk.split():
            if len(part) >= 2:
                units.append(part)
    return units


embedding_service = EmbeddingService()
