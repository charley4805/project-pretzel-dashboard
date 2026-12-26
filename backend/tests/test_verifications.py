import asyncio

import pytest
from fastapi import HTTPException

from app.api.routes import verifications


def _decision(**kw):
    base = dict(kind="license", subject_id="abc", snapshot="TX 1", approve=True)
    return verifications.Decision(**{**base, **kw})


def test_reviewer_comes_from_the_session(monkeypatch):
    sent = {}

    async def fake_post(path, body):
        sent.update(body)
        return 200, {"approved": True}

    monkeypatch.setattr(verifications, "knot_post", fake_post)
    assert asyncio.run(verifications.decide(_decision(), admin={"sub": "owner@example.com"})) == {"approved": True}
    assert sent["reviewer"] == "owner@example.com"


def test_reject_needs_a_reason():
    with pytest.raises(HTTPException) as err:
        asyncio.run(verifications.decide(_decision(approve=False, reason="  "), admin={}))
    assert err.value.status_code == 422


def test_knot_401_is_not_passed_to_the_browser(monkeypatch):
    async def fake_post(path, body):
        return 401, {}

    monkeypatch.setattr(verifications, "knot_post", fake_post)
    with pytest.raises(HTTPException) as err:
        asyncio.run(verifications.decide(_decision(), admin={}))
    assert err.value.status_code == 502
