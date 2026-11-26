"""全局速率限制器 — 避免循环引用，独立于 main.py。"""

import warnings

from fastapi import Request
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.config import settings


def _client_key(request: Request) -> str:
    """限流键：默认取直连 IP；部署在可信反代后按 X-Forwarded-For 取真实客户端。"""
    if settings.TRUST_PROXY:
        xff = request.headers.get("X-Forwarded-For")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    return get_remote_address(request)


# config_filename 必须显式给值：slowapi 在它为 None 且当前目录存在 .env 时，会把 .env
# 交给 Starlette 的 Config，而后者用 open() 的默认编码（简体中文 Windows 即 cp936/GBK）
# 读取——backend/.env 一出现非 ASCII 字节，import app.limiter 就 UnicodeDecodeError 退出。
# 限流器不从文件读任何配置，所以给空文件名彻底断开这次读取；Starlette 对不存在的文件会
# warn 一句「Config file '' not found.」，按消息精确过滤掉，不影响其他告警。
with warnings.catch_warnings():
    warnings.filterwarnings('ignore', message=r"Config file '' not found\.")
    limiter = Limiter(key_func=_client_key, default_limits=["200/minute"], config_filename='')
