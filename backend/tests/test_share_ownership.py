"""SEC-03: share management is scoped to the creating user."""

import pytest

from app.models.share_link import ShareLink
from app.models.user import User
from app.services.auth_service import create_access_token, hash_password
from tests.conftest import create_test_question, create_test_subject


async def _create_share(client, question_id: int, headers: dict[str, str]) -> str:
    response = await client.post(
        f"/api/share/{question_id}", json={}, headers=headers
    )
    assert response.status_code == 200
    return response.json()["data"]["token"]


@pytest.mark.asyncio
async def test_share_management_lists_only_own_and_admin_legacy_links(
    client, db_session, auth_headers
) -> None:
    subject = await create_test_subject(client, headers=auth_headers)
    question = await create_test_question(
        client, subject["id"], headers=auth_headers
    )
    qid = question["id"]
    other = User(
        username="other-share-user", password_hash=hash_password("other-password"),
        role="user",
    )
    db_session.add(other)
    await db_session.flush()
    other_token = create_access_token(
        {"sub": other.username, "role": other.role}
    )
    other_headers = {"Authorization": f"Bearer {other_token}"}

    admin_share = await _create_share(client, qid, auth_headers)
    other_share = await _create_share(client, qid, other_headers)
    legacy_share = ShareLink(question_id=qid, user_id=None, token="legacy-share-test")
    db_session.add(legacy_share)
    await db_session.flush()

    other_by_question = await client.get(
        f"/api/share/list/{qid}", headers=other_headers
    )
    other_all = await client.get("/api/share/", headers=other_headers)
    assert other_by_question.status_code == 200
    assert other_all.status_code == 200
    assert {item["token"] for item in other_by_question.json()["data"]} == {
        other_share
    }
    assert {item["token"] for item in other_all.json()["data"]["items"]} == {
        other_share
    }

    admin_by_question = await client.get(
        f"/api/share/list/{qid}", headers=auth_headers
    )
    admin_all = await client.get("/api/share/", headers=auth_headers)
    assert {item["token"] for item in admin_by_question.json()["data"]} == {
        admin_share, legacy_share.token
    }
    assert {item["token"] for item in admin_all.json()["data"]["items"]} == {
        admin_share, legacy_share.token
    }

    public_view = await client.get(f"/api/share/{legacy_share.token}")
    assert public_view.status_code == 200
    assert public_view.json()["data"]["id"] == qid

    for token in (admin_share, legacy_share.token):
        denied = await client.delete(
            f"/api/share/{token}", headers=other_headers
        )
        assert denied.status_code == 403

    assert (await client.delete(
        f"/api/share/{legacy_share.token}", headers=auth_headers
    )).status_code == 200
    assert (await client.delete(
        f"/api/share/{other_share}", headers=other_headers
    )).status_code == 200
