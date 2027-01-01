"""Posts and replies are about what Pretzel does, and what it can't do is raised with a person."""
import json

import pytest

from app.agents import capabilities, engagement, review, runtime, slack_approvals as slack, slack_engagement, social_ops, store
from app.agents.config import store as config_store
from app.agents.prompts import social_system
from tests.test_engagement_cards import FakeLLM, clean, mention, run, use_llm  # noqa: F401 - fixture
from tests.test_slack_approvals import fake_slack, post  # noqa: F401 - fixture

GAP = "a document checklist"


def test_the_writer_is_told_what_pretzel_does_and_does_not_do():
    prompt = social_system(config_store.get("social"))
    assert "lien waiver forms or signing" in prompt and "lien_waivers:" in prompt and "milestone_payments:" in prompt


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
