"""Legacy share passwords must work without weakening malformed-hash handling."""

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models.share_link import ShareLink
from app.services.auth_service import hash_password, verify_password
from tests.conftest import create_test_question, create_test_subject


@pytest.mark.asyncio
async def test_legacy_sha256_share_password_upgrades_only_after_success(
    client, db_session, auth_headers,
):
    subject = await create_test_subject(client, "share-password-subject", headers=auth_headers)
    question = await create_test_question(client, subject["id"], headers=auth_headers)
    legacy_hash = hashlib.sha256(b"correct-legacy-secret").hexdigest()
    db_session.add(ShareLink(
        question_id=question["id"], token="legacy-password-share",
        password_hash=legacy_hash,
    ))
    await db_session.flush()

    locked = await client.get("/api/share/legacy-password-share")
    assert locked.status_code == 200
    assert locked.json()["data"]["need_password"] is True

    wrong = await client.post(
        "/api/share/legacy-password-share/verify", json={"password": "wrong"}
    )
    assert wrong.status_code == 403
    link = (await db_session.execute(
        select(ShareLink).where(ShareLink.token == "legacy-password-share")
    )).scalar_one()
    assert link.password_hash == legacy_hash

    right = await client.post(
        "/api/share/legacy-password-share/verify",
        json={"password": "correct-legacy-secret"},
    )
    assert right.status_code == 200
    assert right.json()["data"]["id"] == question["id"]
    assert link.password_hash.startswith("$2")
    assert verify_password("correct-legacy-secret", link.password_hash)
    repeat = await client.post(
        "/api/share/legacy-password-share/verify",
        json={"password": "correct-legacy-secret"},
    )
    assert repeat.status_code == 200


@pytest.mark.parametrize(
    ("stored_hash", "password", "expected_status"),
    [
        ("bcrypt", "correct-modern-secret", 200),
        ("bcrypt", "wrong", 403),
        ("not-a-hash", "anything", 403),
        ("$2b$bad", "anything", 403),
    ],
)
@pytest.mark.asyncio
async def test_modern_or_malformed_share_passwords(
    client, db_session, auth_headers, stored_hash, password, expected_status,
):
    subject = await create_test_subject(
        client, f"subject-{stored_hash}-{password}", headers=auth_headers,
    )
    question = await create_test_question(client, subject["id"], headers=auth_headers)
    value = hash_password("correct-modern-secret") if stored_hash == "bcrypt" else stored_hash
    token = f"share-{stored_hash}-{password}"
    db_session.add(ShareLink(
        question_id=question["id"], token=token, password_hash=value,
    ))
    await db_session.flush()

    response = await client.post(f"/api/share/{token}/verify", json={"password": password})
    assert response.status_code == expected_status


@pytest.mark.asyncio
async def test_expired_and_deleted_share_passwords_stay_unavailable(
    client, db_session, auth_headers,
):
    subject = await create_test_subject(client, "expired-share-subject", headers=auth_headers)
    question = await create_test_question(client, subject["id"], headers=auth_headers)
    db_session.add(ShareLink(
        question_id=question["id"], token="expired-password-share",
        password_hash=hashlib.sha256(b"secret").hexdigest(),
        expires_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
    ))
    await db_session.flush()

    expired = await client.post(
        "/api/share/expired-password-share/verify", json={"password": "secret"}
    )
    deleted = await client.post(
        "/api/share/deleted-password-share/verify", json={"password": "secret"}
    )
    assert expired.status_code == 410
    assert deleted.status_code == 404
