from unittest.mock import patch

import pytest
from bson import ObjectId
from fastapi import HTTPException
from starlette.requests import Request

from app.api import admin, instances
from app.api.auth import auth_callback, oauth
from app.core.database import _client_options
from app.models.instance import LaunchRequest


def make_request(session=None):
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                    "client": ("127.0.0.1", 1), "session": session or {}})


async def add_user(db, **fields):
    doc = {"_id": ObjectId(), "email": "u@test.edu", "role": "student", **fields}
    await db.users.insert_one(doc)
    return doc


def test_tls_only_when_uri_requests_it():
    assert _client_options("mongodb://mongo:27017/") == {}
    assert "tlsCAFile" in _client_options("mongodb+srv://u:p@cluster.example.net/")
    assert "tlsCAFile" in _client_options("mongodb://host/?tls=true")


@pytest.mark.asyncio
async def test_suspended_admin_is_refused(mock_db):
    user = await add_user(mock_db, role="admin", suspended=True)
    with pytest.raises(HTTPException) as err:
        await admin.require_admin(make_request({"user_id": str(user["_id"])}))
    assert err.value.status_code == 401


@pytest.mark.asyncio
async def test_instructor_cannot_delete_staff(mock_db):
    actor = await add_user(mock_db, role="instructor", email="i@test.edu")
    target = await add_user(mock_db, role="admin", email="a@test.edu")
    with pytest.raises(HTTPException) as err:
        await admin.delete_student(make_request({"user_id": str(actor["_id"])}), str(target["_id"]))
    assert err.value.status_code == 403
    assert await mock_db.users.find_one({"_id": target["_id"]})


@pytest.mark.asyncio
async def test_restricted_variant_cannot_launch(mock_db):
    user = await add_user(mock_db)
    await mock_db.variant_access.insert_one({
        "student_id": "u@test.edu", "lab_id": admin.normalize_lab_id("1"),
        "variant_id": "1a", "permission": "Restricted"})
    with pytest.raises(HTTPException) as err:
        # call beneath the rate-limit decorator
        await instances.launch.__wrapped__(LaunchRequest(lab_id="1", variant_id="1a"), make_request(), user)
    assert err.value.status_code == 403
    assert "variant" in err.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize("next_url,expected", [("/profile", "/profile"), ("//evil.example", "/labs"), ("", "/labs")])
async def test_oauth_returns_to_requested_page(next_url, expected):
    async def fake_token(request):
        return {"userinfo": {"email": "new@test.edu", "email_verified": True}}

    with patch.object(oauth.google, "authorize_access_token", fake_token):
        res = await auth_callback(make_request({"oauth_next": next_url}))
    assert res.headers["location"].endswith(expected)
