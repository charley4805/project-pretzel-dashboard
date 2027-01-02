"""Posts and replies are about what Pretzel does, and what it can't do is raised with a person."""
import json

import pytest

from app.agents import capabilities, engagement, review, runtime, slack_approvals as slack, slack_engagement, social_ops, store
from app.agents.config import store as config_store
from app.agents.llm import AgentRuntimeError
from app.agents.prompts import social_system
from tests.test_engagement_cards import FakeLLM, clean, mention, run, use_llm  # noqa: F401 - fixture
from tests.test_slack_approvals import fake_slack, post  # noqa: F401 - fixture

GAP = "holding a payment for a supplier's missing lien waiver"


def test_the_writer_is_told_what_pretzel_does_and_does_not_do():
    prompt = social_system(config_store.get("social"))
    assert "lien waiver forms or signing" in prompt and "lien_waivers:" in prompt and "milestone_payments:" in prompt
    assert "closeout_checklist:" in prompt and "a document checklist" not in prompt
    assert "punch_list:" in prompt and "punch_list_hold:" in prompt and "an item-by-item punch list" not in prompt
    assert "save it as a PDF" in prompt and "printed or PDF punch list" not in prompt and GAP[:22] in prompt
    assert "supplier_waivers:" in prompt and "tracking lien waivers from suppliers" not in prompt
    assert "retainage_hold:" in prompt and "until the closeout checklist is complete" not in prompt


def test_the_reviewer_gets_the_same_list(monkeypatch):
    seen = {}

    async def critic(kind, draft, *, rules, facts, extra=""):
        seen["facts"] = facts
        return {"passed": True, "score": 90, "unsupportedClaims": [], "issues": [], "model": "m"}

    monkeypatch.setattr(review, "critic", critic)
    run(review.review_post(post(), config_store.get("social"), critic_on=True))
    assert "milestone_payments:" in seen["facts"]


@pytest.mark.parametrize("answer, warning", [
    ({"capability": "none", "productGap": ""}, "Not about anything Pretzel does"),
    ({"capability": "documents", "productGap": GAP}, f"Pretzel doesn't do this yet: {GAP}"),
    ({"capability": "documents", "productGap": ""}, None),
])
def test_a_generated_post_carries_its_warning_to_slack(monkeypatch, fake_slack, answer, warning):  # noqa: F811
    class LLM(FakeLLM):
        def status(self):
            return {"mode": "live"}

        async def generate(self, **kw):
            from types import SimpleNamespace
            assert set(capabilities.FIELDS) <= set(kw["json_schema"]["required"])
            return SimpleNamespace(data={"variants": {"linkedin": "Keep signed papers with the job."}, "hashtags": [],
                                         **answer}, source="claude", model="m", run_id="r", usage=None)

    monkeypatch.setattr(runtime, "get_llm", lambda: LLM())
    item = run(runtime.generate_post("closeout", ["linkedin"], "educational", None))
    assert item["review"]["passed"] is (warning is None)
    text = json.dumps(slack.card(item))
    assert (warning in text) if warning else ("Quality review" not in text)


def test_editing_a_post_clears_the_warning_about_the_old_words():
    item = post(capability="documents", productGap=GAP)
    social_ops.edit_post(item["id"], {"linkedin": "Store the signed copy with the job."})
    assert capabilities.issues(item) == []


def test_a_reply_that_needs_a_missing_feature_says_so_on_the_card(monkeypatch):
    class LLM(FakeLLM):
        async def generate(self, **kw):
            out = await super().generate(**kw)
            out.data.update(capability="milestone_payments", productGap=GAP)
            return out

    use_llm(monkeypatch, LLM())
    item = mention(status="new", draft=None)
    run(engagement.draft_reply(item["id"]))
    assert GAP in json.dumps(slack_engagement.card(item))
    engagement.edit_draft(item["id"], "You can store the signed copy today.")
    assert GAP not in json.dumps(slack_engagement.card(store.ENGAGEMENT[0]))


ON_TOPIC = {"text": "Request the lien waiver in Pretzel.", "capability": "lien_waivers", "productGap": ""}
OFF_TOPIC = {"text": "Call your subs more.", "capability": "none", "productGap": GAP}
ASKS = {"text": "Supplier waiver missing? Pretzel doesn't hold the payment for it yet. What would you need?",
        "capability": "documents", "productGap": GAP}


def writes(monkeypatch, *drafts):
    """Claude answers with these drafts in turn; returns the prompts it got."""
    from types import SimpleNamespace
    prompts, left = [], list(drafts)

    class LLM(FakeLLM):
        def status(self):
            return {"mode": "live"}

        async def generate(self, **kw):
            prompts.append(kw["prompt"])
            d = left.pop(0)
            return SimpleNamespace(data={"variants": {p: d["text"] for p in ("linkedin", "twitter")}, "hashtags": [],
                                         "capability": d["capability"], "productGap": d["productGap"]},
                                   source="claude", model="m", run_id="r", usage=None)

    monkeypatch.setattr(runtime, "get_llm", lambda: LLM())
    return prompts


def generate(kind="educational"):
    return run(runtime.generate_post("closeout", ["linkedin"], kind, None))


def test_an_off_product_draft_is_rewritten_and_the_missing_feature_is_kept_as_an_idea(monkeypatch, fake_slack):  # noqa: F811
    prompts = writes(monkeypatch, OFF_TOPIC, ON_TOPIC)
    item = generate()
    assert len(prompts) == 2 and "Not about anything Pretzel does" in prompts[1]
    assert "lien waiver" in item["variants"]["linkedin"] and item["status"] == "draft"
    text = json.dumps(slack.card(item))
    assert f"Feature idea: the topic needed {GAP}" in text and "post_approve" in text


def test_a_post_that_stays_off_product_cannot_be_approved_until_edited(monkeypatch, fake_slack):  # noqa: F811
    writes(monkeypatch, OFF_TOPIC, OFF_TOPIC)
    item = generate()
    assert item["status"] == "needs_review" and "post_approve" not in json.dumps(slack.card(item))
    with pytest.raises(AgentRuntimeError, match="about what Pretzel does"):
        run(social_ops.approve_post(item["id"]))
    with pytest.raises(AgentRuntimeError, match="about what Pretzel does"):  # the same text sent back is no edit
        run(social_ops.approve_post(item["id"], variants=dict(item["variants"])))
    social_ops.edit_post(item["id"], {"linkedin": "Request the lien waiver in Pretzel."})
    assert "post_approve" in json.dumps(slack.card(item))


def test_a_feature_question_may_be_about_a_missing_feature(monkeypatch, fake_slack):  # noqa: F811
    prompts = writes(monkeypatch, ASKS)
    item = generate(capabilities.FEATURE_QUESTION)
    assert len(prompts) == 1 and "feature question" in prompts[0]
    assert item["status"] == "draft" and item["review"]["passed"]
    assert "Feature question ready" in json.dumps(slack.card(item))


@pytest.mark.parametrize("change, problem", [
    ({"text": "Pretzel doesn't track missing papers yet."}, "has to ask"),
    ({"text": "Want to see every missing paper?"}, "Doesn't say that Pretzel can't"),
    ({"productGap": ""}, "Doesn't name the missing feature"),
])
def test_a_feature_question_must_be_honest_and_ask(monkeypatch, change, problem):
    bad = {**ASKS, **change}
    writes(monkeypatch, bad, bad)
    item = generate(capabilities.FEATURE_QUESTION)
    assert any(problem in i for i in capabilities.issues(item)) and item["status"] == "needs_review"


def test_a_feature_question_waits_for_a_person_in_auto_mode(monkeypatch):
    cfg = config_store.get("social").model_copy(update={"publishMode": "auto"})
    monkeypatch.setattr(config_store, "get", lambda kind: cfg)
    monkeypatch.setattr(social_ops, "_POST_TYPES", [capabilities.FEATURE_QUESTION])
    writes(monkeypatch, ASKS)
    res = run(social_ops.autopilot_tick(force=True))
    assert res["action"] == "queued" and "wait for a person" in res["reason"]
