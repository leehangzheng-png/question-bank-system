"""内存 TTL 缓存服务。

用于缓存高频读取的 API 数据（科目树、标签列表、统计）。
数据变更时主动调 invalidate() 清除。
"""

from __future__ import annotations

import time
import threading
from typing import Any


class TTLCache:
    """简单的内存 TTL 缓存。

    线程安全，支持按 key 设置独立 TTL。
    """

    def __init__(self):
        self._store: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        """获取缓存值，过期返回 None。"""
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if time.monotonic() > expires_at:
                del self._store[key]
                return None
            return value

    def set(self, key: str, value: Any, ttl_seconds: int = 300) -> None:
        """设置缓存（默认 5 分钟 TTL）。"""
        with self._lock:
            self._store[key] = (time.monotonic() + ttl_seconds, value)

    def delete(self, key: str) -> None:
        """删除指定 key。"""
        with self._lock:
            self._store.pop(key, None)

    def clear(self) -> None:
        """清除所有缓存。"""
        with self._lock:
            self._store.clear()


# 全局缓存实例
cache = TTLCache()

# 缓存 Key 常量
CACHE_SUBJECT_TREE = "subject:tree"
CACHE_TAG_LIST = "tag:list"
CACHE_STATS_OVERVIEW = "stats:overview"
