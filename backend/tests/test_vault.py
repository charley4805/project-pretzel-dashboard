"""
Knowledge vault: only answers a person confirmed may reach a customer.

The seeded articles used to be invented policy (a 30-day refund window, SSO,
a status page) that the support agent quoted as fact. They are now questions
marked needs_review, and grounding uses verified articles only.
"""
import copy
import json

import pytest
from fastapi.testclient import TestClient

from app.agents import store, vault_state
from app.main import app

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents"
REFUND_CONV = "2"  # "Can I get a refund for last month?..."


@pytest.fixture(autouse=True)
def fresh_vault():
    saved = copy.deepcopy(store.VAULT)
    deleted = list(vault_state.DELETED)
    yield
    store.VAULT[:] = saved
    vault_state.DELETED[:] = deleted


def test_seeds_are_unconfirmed_questions():
    vault = client.get(f"{BASE}/vault").json()
    assert vault and all(a["status"] == "needs_review" and a["question"] for a in vault)


def test_unconfirmed_policy_never_reaches_a_draft():
    draft = client.post(f"{BASE}/support/conversations/{REFUND_CONV}/reply", json={}).json()
    assert "30 days" not in draft["reply"]
    assert draft["sources"] == []
    assert "Refund policy" in [t["title"] for t in draft["unconfirmedTopics"]]
    assert "confirming" in draft["reply"]


def test_confirmed_answer_grounds_the_draft():
    answer = "Refunds are available within 14 days of a charge. Billing approves them; allow 5 business days."
    r = client.put(f"{BASE}/vault/kv-1", json={"content": answer, "status": "verified"})
    assert r.status_code == 200, r.text
    assert r.json()["verifiedAt"]
    draft = client.post(f"{BASE}/support/conversations/{REFUND_CONV}/reply", json={}).json()
    assert draft["sources"] == ["Refund policy"]
    assert "14 days" in draft["reply"]
    assert "Refund policy" not in [t["title"] for t in draft["unconfirmedTopics"]]


def test_cannot_confirm_an_empty_or_draft_answer():
    assert client.put(f"{BASE}/vault/kv-8", json={"status": "verified"}).status_code == 422
    r = client.put(f"{BASE}/vault/kv-1", json={"status": "verified"})  # still the DRAFT text
    assert r.status_code == 422 and "DRAFT" in r.json()["detail"]
    assert client.get(f"{BASE}/vault").json()[0]["status"] == "needs_review"  # nothing half-written


def test_unconfirming_takes_an_article_out_of_grounding():
    client.put(f"{BASE}/vault/kv-1", json={"content": "Refunds within 14 days.", "status": "verified"})
    client.put(f"{BASE}/vault/kv-1", json={"status": "needs_review"})
    assert store.search_vault("refund please", "support") == []


def test_create_and_delete():
    r = client.post(f"{BASE}/vault", json={"title": "Max upload size", "content": "Files up to 250 MB.", "tags": ["Upload"]})
    art = r.json()
    assert r.status_code == 200 and art["status"] == "verified" and art["tags"] == ["upload"]
    q = client.post(f"{BASE}/vault", json={"title": "Do we support DWG?", "question": "Do we support DWG files?"}).json()
    assert q["status"] == "needs_review"
    assert client.delete(f"{BASE}/vault/{art['id']}").status_code == 200
    assert client.delete(f"{BASE}/vault/{art['id']}").status_code == 404
    assert client.put(f"{BASE}/vault/nope", json={"title": "x"}).status_code == 404


def test_one_shared_word_is_not_relevance():
    client.put(f"{BASE}/vault/kv-2", json={"content": "Escalate SSO lockouts to the security team.", "status": "verified"})
    assert store.search_vault("Hi team, uploads fail on 40MB PDF drawings", "support") == []
    assert [a["id"] for a in store.search_vault("our SSO login is broken", "support")] == ["kv-2"]


def test_vault_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("VAULT_PATH", str(tmp_path / "vault.json"))
    client.put(f"{BASE}/vault/kv-1", json={"content": "Refunds within 14 days.", "status": "verified"})
    client.delete(f"{BASE}/vault/kv-15")
    saved = json.loads((tmp_path / "vault.json").read_text())
    assert "kv-15" in saved["deleted"]

    # Restart: the module re-seeds, then load() restores what people changed.
    seeds = [a for a in copy.deepcopy(saved["articles"]) if a["id"] != "kv-1"]
    store.VAULT[:] = seeds + [{"id": "kv-1", "status": "needs_review", "content": "", "title": "Refund policy",
                               "category": "support", "tags": []},
                              {"id": "kv-15", "status": "needs_review", "content": "", "title": "Support hours",
                               "category": "support", "tags": []},
                              {"id": "kv-99", "status": "needs_review", "content": "", "title": "New seed",
                               "category": "support", "tags": []}]
    vault_state.load()
    by_id = {a["id"]: a for a in store.VAULT}
    assert by_id["kv-1"]["status"] == "verified" and by_id["kv-1"]["content"] == "Refunds within 14 days."
    assert "kv-15" not in by_id          # deleted stays deleted
    assert "kv-99" in by_id              # a seed added in a later release appears
