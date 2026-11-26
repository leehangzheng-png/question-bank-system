"""列表缩略图：按需生成、缓存命中、非法尺寸、权限与删题清理。"""
import os
from io import BytesIO

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from PIL import Image
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.user import User
from app.services.auth_service import create_access_token
from app.services.image_service import image_service


def noisy_png(width: int = 900, height: int = 700) -> bytes:
    """随机像素：体积接近真实扫描图，缩略图收益才测得出。"""
    buffer = BytesIO()
    Image.frombytes('RGB', (width, height), os.urandom(width * height * 3)).save(buffer, format='PNG')
    return buffer.getvalue()


@pytest_asyncio.fixture
async def assets(tmp_path, monkeypatch):
    import app.database as database
    engine = create_async_engine('sqlite+aiosqlite:///' + str(tmp_path / 'bank.db'))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with factory() as db:
        db.add_all([User(username='a', role='admin', password_hash='test'),
                    User(username='b', role='admin', password_hash='test')])
        await db.commit()
    upload = tmp_path / 'uploads'
    upload.mkdir()
    thumbs = tmp_path / 'thumbs'
    monkeypatch.setattr(settings, 'UPLOAD_DIR', str(upload))
    monkeypatch.setattr(settings, 'THUMB_DIR', str(thumbs))
    monkeypatch.setattr(image_service, '_upload_root', upload)
    monkeypatch.setattr(database, 'async_session_factory', factory)

    async def dependency():
        async with factory() as db:
            try:
                yield db
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    app.dependency_overrides[get_db] = dependency
    headers = {name: {'Authorization': 'Bearer ' + create_access_token({'sub': name})} for name in ['a', 'b']}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        subject = (await client.post('/api/subjects/', json={'name': '缩略图科目'},
                                     headers=headers['a'])).json()['data']
        question = (await client.post('/api/questions/', json={'subject_id': subject['id'], 'type': 3,
            'content': '原题', 'answer': True}, headers=headers['a'])).json()['data']
        yield client, headers, factory, upload, thumbs, subject, question
    app.dependency_overrides.clear()
    await engine.dispose()


async def attach_image(assets, *, bind_to_question: bool = True):
    """走真实的草稿 → 上传 → 绑定链路，拿到题库里的图片引用。"""
    client, headers, _, upload, thumbs, subject, question = assets
    draft = (await client.post('/api/images/drafts', headers=headers['a'],
        json={'question_id': question['id'] if bind_to_question else None})).json()['data']['id']
    raw = noisy_png()
    response = await client.post(f'/api/images/drafts/{draft}/upload', headers=headers['a'],
        files={'file': ('scan.png', raw, 'image/png')})
    assert response.status_code == 200, response.text
    path = response.json()['data']['path']
    if bind_to_question:
        response = await client.put(f"/api/questions/{question['id']}", headers=headers['a'],
            json={'content': '原题 {{img:0}}', 'images': [path], 'image_draft_id': draft})
        assert response.status_code == 200, response.text
        path = response.json()['data']['images'][0]
    return path, raw, draft


@pytest.mark.asyncio
async def test_thumbnail_is_smaller_webp_and_cached(assets):
    client, headers, _, _, thumbs, _, _ = assets
    path, raw, _ = await attach_image(assets)

    original = await client.get('/uploads/' + path)
    assert original.status_code == 200
    assert original.headers['content-type'].startswith('image/png')
    assert original.content == raw
    assert not thumbs.exists() or not any(thumbs.rglob('*.webp')), '普通请求不该顺手生成缩略图'

    response = await client.get('/uploads/' + path + '?thumb=320')
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'image/webp'
    assert response.content[:4] == b'RIFF' and response.content[8:12] == b'WEBP'
    assert len(response.content) < len(raw) / 4, f'缩略图 {len(response.content)} 应远小于原图 {len(raw)}'
    with Image.open(BytesIO(response.content)) as image:
        assert max(image.size) == 320

    cached = await client.get('/uploads/' + path + '?thumb=320')
    assert cached.content == response.content
    files = list(thumbs.rglob('*.webp'))
    assert len(files) == 1, f'同一张图一个尺寸只该有一个缓存文件，实际 {files}'


@pytest.mark.asyncio
@pytest.mark.parametrize('size', ['8', '5000', 'abc'])
async def test_thumbnail_size_is_validated(assets, size):
    client, headers, _, _, _, _, _ = assets
    path, _, _ = await attach_image(assets)
    response = await client.get('/uploads/' + path + '?thumb=' + size)
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_pending_thumbnail_keeps_the_same_privacy_as_the_original(assets):
    client, headers, _, _, _, _, _ = assets
    path, _, _ = await attach_image(assets, bind_to_question=False)
    for headers_ in (None, headers['b']):
        assert (await client.get('/uploads/' + path + '?thumb=320', headers=headers_ or {})).status_code == 404
    response = await client.get('/uploads/' + path + '?thumb=320', headers=headers['a'])
    assert response.status_code == 200
    assert response.headers['content-type'] == 'image/webp'


@pytest.mark.asyncio
async def test_reclaiming_image_removes_its_thumbnails(assets):
    """图片回收（删题/清理都走这条路）时，派生缩略图必须一起消失。"""
    from app.services.image_service import image_service
    client, headers, _, _, thumbs, _, question = assets
    path, _, _ = await attach_image(assets)
    assert (await client.get('/uploads/' + path + '?thumb=320')).status_code == 200
    assert (await client.get('/uploads/' + path + '?thumb=200')).status_code == 200
    question_thumbs = thumbs / 'q' / str(question['id'])
    assert len(list(question_thumbs.glob('*.webp'))) == 2

    assert image_service.delete(path) is True
    assert not question_thumbs.exists(), '原图回收后缩略图不该留下'


@pytest.mark.asyncio
async def test_small_image_is_never_upscaled(assets):
    """原图本来就比目标尺寸小：放大了只会更糊更大，直接给原图并记下跳过。"""
    client, headers, _, upload, thumbs, _, _ = assets
    path, _, _ = await attach_image(assets)
    target = upload / path
    buffer = BytesIO()
    Image.frombytes('RGB', (200, 150), os.urandom(200 * 150 * 3)).save(buffer, format='PNG')
    target.write_bytes(buffer.getvalue())

    response = await client.get('/uploads/' + path + '?thumb=320')
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('image/png')
    assert response.content == buffer.getvalue(), '小图必须原样返回'
    assert any(thumbs.rglob('*.skip')), '跳过决定要留痕，别每次都重算'
    assert not list(thumbs.rglob('*.webp'))

    again = await client.get('/uploads/' + path + '?thumb=320')
    assert again.content == buffer.getvalue()


@pytest.mark.asyncio
async def test_thumbnail_bigger_than_original_is_skipped(assets):
    """线条图重编码后反而更大：宁可用原图，也不让网络更慢。"""
    client, headers, _, upload, thumbs, _, _ = assets
    path, _, _ = await attach_image(assets)
    image = Image.new('RGB', (400, 300), (255, 255, 255))
    for x in range(0, 400, 40):
        for y in range(0, 300, 40):
            image.paste((0, 0, 0), (x, y, x + 20, y + 20))
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    (upload / path).write_bytes(buffer.getvalue())

    response = await client.get('/uploads/' + path + '?thumb=320')
    assert response.status_code == 200
    assert response.content == buffer.getvalue(), '缩略图更大时必须回退原图'
    assert not list(thumbs.rglob('*.webp'))
    assert any(thumbs.rglob('*.skip'))


@pytest.mark.asyncio
async def test_broken_image_falls_back_to_original(assets):
    """不是合法图片（历史坏文件）时回退原图，而不是 500。"""
    client, headers, _, upload, thumbs, _, _ = assets
    path, _, _ = await attach_image(assets)
    target = upload / path
    target.write_bytes(b'not really a png')
    response = await client.get('/uploads/' + path + '?thumb=320')
    assert response.status_code == 200
    assert response.content == b'not really a png'
    assert not list(thumbs.rglob('*.webp'))
