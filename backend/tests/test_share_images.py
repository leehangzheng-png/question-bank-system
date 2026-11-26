"""Public images are capabilities scoped to a live share and its current question."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from sqlalchemy import select

from app.config import settings
from app.models.question import Question
from app.models.share_link import ShareLink
from app.models.subject import Subject

PNG = b"\x89PNG\r\n\x1a\nshare-image"


async def make_share(client, db_session, auth_headers, tmp_path, monkeypatch, password=None):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    subject = Subject(name="share images")
    db_session.add(subject)
    await db_session.flush()
    q = Question(subject_id=subject.id, type=5, content="before {{img:0}} $x^2$ after",
                 options=["A. option {{img:1}}"], answer="answer {{img:2}}",
                 explanation="explain {{img:3}}", images=[])
    db_session.add(q)
    await db_session.flush()
    q.images = [f"q/{q.id}/image-{i}.png" for i in range(4)]
    for path in q.images:
        full = tmp_path / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(PNG)
    await db_session.flush()
    res = await client.post(f"/api/share/{q.id}", json={"password": password}, headers=auth_headers)
    assert res.status_code == 200, res.text
    token = res.json()["data"]["token"]
    link = (await db_session.execute(select(ShareLink).where(ShareLink.token == token))).scalar_one()
    return q, link


@pytest.mark.asyncio
@pytest.mark.parametrize("password", [None, "secret-password"])
async def test_share_image_addresses_are_private_capabilities(client, db_session, auth_headers, tmp_path, monkeypatch, password):
    # Valid tokens may end with q: their route suffix is q/images, not a private q/ path.
    monkeypatch.setattr(ShareLink, 'generate_token', staticmethod(lambda: 'abcdefghijklmnoq'))
    q, link = await make_share(client, db_session, auth_headers, tmp_path, monkeypatch, password)
    res = await client.get(f"/api/share/{link.token}")
    if password:
        assert res.json()["data"].get("images", []) == []
        assert "signature=" not in res.text
        denied = await client.post(f"/api/share/{link.token}/verify", json={"password": "wrong"})
        assert denied.status_code == 403
        assert "signature=" not in denied.text
        res = await client.post(f"/api/share/{link.token}/verify", json={"password": password})
    data = res.json()["data"]
    assert all(private_path not in res.text for private_path in q.images)
    assert [urlsplit(url).path for url in data['images']] == [
        f'/api/share/{link.token}/images/{index}' for index in range(4)
    ]
    assert "{{img:0}}" in data["content"] and "{{img:2}}" in data["answer"]
    assert len(data["images"]) == 4
    for url in data["images"]:
        image = await client.get(url)
        assert image.status_code == 200, image.text
        assert image.content == PNG
        assert image.headers["cache-control"] == "private, no-store"
        assert image.headers["x-content-type-options"] == "nosniff"
        assert (await client.get(url.replace("/api/", "/api/v1/"))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["tamper", "index", "negative", "other-token", "expired-url", "future-url", "deleted", "expired-link", "password", "revision", "swapped-image", "unsafe", "other-question", "missing"])
async def test_share_image_rejects_stale_or_wrong_capability(client, db_session, auth_headers, tmp_path, monkeypatch, mutation):
    q, link = await make_share(client, db_session, auth_headers, tmp_path, monkeypatch)
    res = await client.get(f"/api/share/{link.token}")
    url = res.json()["data"]["images"][0]
    if mutation == "tamper":
        url += "0"
    elif mutation in {"index", "negative"}:
        url = url.replace("/images/0", "/images/" + ("1" if mutation == "index" else "-1"))
    elif mutation == "other-token":
        other = await client.post(f"/api/share/{q.id}", json={}, headers=auth_headers)
        url = url.replace(link.token, other.json()["data"]["token"])
    elif mutation in {"expired-url", "future-url"}:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        query["expires"] = ["1" if mutation == "expired-url" else "9999999999"]
        url = parts.path + "?" + urlencode(query, doseq=True)
    elif mutation == "deleted":
        await db_session.delete(link)
    elif mutation == "expired-link":
        link.expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    elif mutation == "password":
        link.password_hash = "changed"
    elif mutation == "revision":
        q.image_revision += 1
    elif mutation == "swapped-image":
        q.images = list(reversed(q.images))
    elif mutation in {"unsafe", "other-question"}:
        q.images = ["smart_doc/source.png" if mutation == "unsafe" else "q/999/image.png"]
    elif mutation == "missing":
        (tmp_path / q.images[0]).unlink()
    await db_session.flush()
    denied = await client.get(url)
    assert denied.status_code in {403, 404, 410}, denied.text
    assert PNG not in denied.content and "q/" not in denied.text


@pytest.mark.asyncio
async def test_share_does_not_issue_unsafe_image_urls(client, db_session, auth_headers, tmp_path, monkeypatch):
    q, link = await make_share(client, db_session, auth_headers, tmp_path, monkeypatch)
    q.images = ["smart_doc/source.png", "q/999/other.png", "../secret.png", f"q/{q.id}/../secret.png"]
    await db_session.flush()
    res = await client.get(f"/api/share/{link.token}")
    assert res.json()["data"]["images"] == [None] * 4
    assert "secret.png" not in res.text and "other.png" not in res.text
