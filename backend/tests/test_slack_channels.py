"""The four channels: created once, you're invited, and each alert lands in the right one."""
import asyncio
import datetime as dt

import pytest

from app.agents import notify, slack_approvals as slack, slack_channels, store


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fake(monkeypatch, tmp_path):
    calls, existing = [], {}

    async def api(method, payload, form=False):
        calls.append((method, payload))
        if method == "conversations.create":
            if payload["name"] in existing:
                return {"ok": False, "error": "name_taken"}
            return {"ok": True, "channel": {"id": "C-" + payload["name"]}}
        if method == "conversations.list":
            return {"ok": True, "channels": [{"name": n, "id": i} for n, i in existing.items()]}
        return {"ok": True}

    async def webhook(payload):
        calls.append(("webhook", payload))

    for name in ("SLACK_APPROVAL_CHANNEL", "ALERT_WEBHOOK_URL", "ALERT_EMAIL", "DIGEST_EMAIL",
                 *(v for _, v in slack_channels.CHANNELS.values())):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_APPROVER_IDS", "U_OK")
    monkeypatch.setenv("SLACK_STATE_PATH", str(tmp_path / "slack.json"))
    monkeypatch.setattr(slack, "_api", api)
    monkeypatch.setattr(notify, "_post_webhook", webhook)
    notify.reset()
    slack.reset()

    class Fake:
        pass

    f = Fake()
    f.calls, f.existing = calls, existing
    yield f
    notify.reset()
    slack.reset()
    store.CONVERSATIONS.clear()


def methods(calls):
    return [m for m, _ in calls]


def test_creates_four_private_channels_and_invites_once_even_after_a_restart(fake):
    run(slack_channels.ensure())
    created = [p for m, p in fake.calls if m == "conversations.create"]
    assert [p["name"] for p in created] == ["pretzel-social", "pretzel-sales", "pretzel-support", "pretzel-daily"]
    assert all(p["is_private"] for p in created)
    assert methods(fake.calls).count("conversations.invite") == 4

    fake.calls.clear()
    slack.reset()  # a redeploy: the IDs come back from the volume
    run(slack_channels.ensure())
    assert not fake.calls and slack_channels.channel_id("daily") == "C-pretzel-daily"


def test_an_existing_channel_is_reused_and_an_override_is_left_alone(fake, monkeypatch):
    fake.existing["pretzel-sales"] = "C-old"
    monkeypatch.setenv("SLACK_CHANNEL_SUPPORT", "C-mine")
    run(slack_channels.ensure())
    assert slack_channels.channel_id("sales") == "C-old"
    assert slack_channels.channel_id("support") == "C-mine"
    assert "pretzel-support" not in [p.get("name") for _, p in fake.calls]


@pytest.mark.parametrize("key, channel", [
    ("breaker:now", "C-pretzel-sales"), ("sales-queue-stalled", "C-pretzel-sales"),
    ("publish-failed:p1", "C-pretzel-social"), ("mentions-stalled", "C-pretzel-social"),
    ("support-waiting", "C-pretzel-support"), ("digest:2026-12-23", "C-pretzel-daily"),
    ("llm-unavailable", "C-pretzel-daily"),
])
def test_alerts_land_in_their_channel(fake, key, channel):
    run(slack_channels.ensure())
    assert run(notify.alert(key, "Title", "Detail"))["delivered"] == ["slack"]
    assert fake.calls[-1][1]["channel"] == channel


def test_webhook_is_the_fallback(fake, monkeypatch):
    run(slack_channels.ensure())
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.test")

    async def broken(method, payload, form=False):
        return {"ok": False, "error": "not_in_channel"}

    monkeypatch.setattr(slack, "_api", broken)
    assert run(notify.alert("k", "Title", "Detail"))["delivered"] == ["webhook"]


def test_a_day_old_unanswered_ticket_is_flagged(fake):
    old = store.now() - dt.timedelta(hours=25)
    store.CONVERSATIONS["a"] = {"status": "active", "updatedAt": old}
    store.CONVERSATIONS["b"] = {"status": "waiting", "updatedAt": old}  # we replied last
    found = [c for c in notify.conditions() if c["key"] == "support-waiting"]
    assert found and found[0]["title"].startswith("1 support ticket")
