"""P3 收口的回归：CORS 允许 PATCH、随机密钥要出声、水印时间用本地墙钟。"""
from datetime import datetime
from unittest.mock import patch

import pytest
from loguru import logger
from pydantic_settings.sources import DotEnvSettingsSource

from app.config import Settings
from app.services.startup_security import validate_startup_security
from app.services.watermark_service import WatermarkService, local_timestamp


@pytest.mark.asyncio
async def test_cors_preflight_advertises_patch(client):
    """收藏夹用 PATCH 写备注/排序；跨源部署时预检必须放行 PATCH。"""
    response = await client.options(
        '/api/favorites/items/1',
        headers={'Origin': 'http://localhost:3000',
                 'Access-Control-Request-Method': 'PATCH'})
    assert response.status_code == 200
    assert 'PATCH' in response.headers['access-control-allow-methods']


def _settings_without_secret(**kwargs) -> Settings:
    with patch.object(DotEnvSettingsSource, '_read_env_files', return_value={}):
        import os
        os.environ.pop('SECRET_KEY', None)
        return Settings(**kwargs)


def test_ephemeral_secret_key_is_announced_in_non_production():
    """没配 SECRET_KEY 时允许随机密钥，但必须提示"重启后令牌全失效"。"""
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format='{message}')
    try:
        settings = _settings_without_secret(APP_ENV='development', APP_WORKER_COUNT=1)
        assert 'SECRET_KEY' not in settings.model_fields_set, '前提：该字段来自默认值'
        validate_startup_security(settings)
    finally:
        logger.remove(sink)

    rendered = '\n'.join(messages)
    assert '随机密钥' in rendered and '令牌' in rendered


def test_explicit_secret_key_does_not_emit_the_ephemeral_warning():
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format='{message}')
    try:
        settings = _settings_without_secret(
            APP_ENV='development', APP_WORKER_COUNT=1,
            SECRET_KEY='Explicit-9f3a-Kx72-mQ84-Zt51-pLw0-7yRv')
        validate_startup_security(settings)
    finally:
        logger.remove(sink)

    assert '随机密钥' not in '\n'.join(messages)


def test_watermark_timestamp_is_local_wall_clock():
    """水印是印给人看的，用本地时间；库内 UTC 由前端换算，两者不混。"""
    assert local_timestamp(datetime(2026, 1, 2, 3, 4)) == '2026-01-02 03:04'

    service = WatermarkService(username='admin')
    prefix, _, stamp = service.text.partition(' | ')
    assert prefix == 'admin'
    assert len(stamp) == 16 and stamp[4] == '-' and stamp[10] == ' ', stamp

def test_watermark_font_fallback_is_logged_not_silent(monkeypatch):
    """字体加载失败要降级并留痕：静默 fallback 会让"水印没中文"这类问题无从查起。"""
    from app.services import watermark_service

    def boom(*args, **kwargs):
        raise OSError('font unavailable')

    monkeypatch.setattr('PIL.ImageFont.truetype', boom)
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), format='{message}')
    try:
        watermark_service.WatermarkService._load_font(12)  # noqa: SLF001 - 直接验证降级分支
    finally:
        logger.remove(sink)

    assert '回退默认字体' in '\n'.join(messages)