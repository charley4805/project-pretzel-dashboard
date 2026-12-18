"""Knowledge base: parsing and chunking always; the database flow when KB_TEST_DATABASE_URL is set.

    KB_TEST_DATABASE_URL=postgresql+asyncpg://user:pass@host:port/db pytest tests/test_knowledge.py

The database must have pgvector and backend/sql/kb_schema.sql applied. Tables are emptied first.
"""
import asyncio
import datetime as dt
import hashlib
import os

import pytest

from app.knowledge import core
from app.knowledge.core import KnowledgeError

TODAY = dt.date(2026, 12, 18)


# ── Parsing, validation, chunking ───────────────────────────────────────────

def test_front_matter_wins_and_upload_is_always_a_draft():
    text = ("---\ntitle: \"Plans and prices\"\naudience: public   # shown to customers\nstatus: approved\n"
            "topic: pricing\nupdated: 2026-12-01\n---\n## Power Pro\nPower Pro is $20.99 a month.\n")
    doc = core.build_doc(text, defaults={"audience": "internal", "topic": "sales"}, today=TODAY)
    assert doc.title == "Plans and prices"
    assert doc.audience == "public" and doc.topic == "pricing"
    assert doc.status == "draft"                     # approval only happens in the dashboard
    assert doc.updated == dt.date(2026, 12, 1)
    assert doc.review_by == dt.date(2026, 12, 1) + dt.timedelta(days=core.REVIEW_DAYS)


def test_plain_markdown_takes_title_from_heading_or_filename():
    assert core.build_doc("# Refund policy\n\nNo refunds on passes.", today=TODAY).title == "Refund policy"
    assert core.build_doc("Some text.", filename="contractor-verification.md", today=TODAY).title == "Contractor verification"
    doc = core.build_doc("Some text.", filename="faq.md", defaults={"title": "Support FAQ"}, today=TODAY)
    assert doc.title == "Support FAQ" and doc.audience == "internal"   # internal unless told otherwise


@pytest.mark.parametrize("bad, msg", [
    ("---\naudience: everyone\n---\nx", "audience"),
    ("---\ntopic: gossip\n---\nx", "topic"),
    ("---\nreview_by: soon\n---\nx", "review_by"),
    ("---\ntitle: Empty\n---\n", "no content"),
])
def test_bad_metadata_is_refused(bad, msg):
    with pytest.raises(KnowledgeError, match=msg):
        core.build_doc(bad, filename="x.md", today=TODAY)


@pytest.mark.parametrize("secret", [
    "sk_live_" + "a" * 24, "whsec_" + "b" * 20, "sk-" + "c" * 30,
    "postgresql://postgres:hunter2@db.example.com:5432/postgres", "-----BEGIN RSA PRIVATE KEY-----",
    "AKIA" + "A" * 16, "ghp_" + "d" * 36,
])
def test_credentials_are_refused(secret):
    with pytest.raises(KnowledgeError, match="never stores credentials"):
        core.build_doc(f"# Doc\n\nThe key is {secret}\n", today=TODAY)


def test_chunks_keep_heading_breadcrumbs_and_size_limit():
    body = "# Pricing\n\nIntro.\n\n## Plans\nAll plans.\n\n### Power Pro\n$20.99 a month.\n\n## Long\n" + \
           "\n\n".join(f"Paragraph {i} " + "x" * 500 for i in range(8)) + "\n\n" + "y" * 4000
    chunks = core.chunk("Pricing", body)
    headings = [h for h, _ in chunks]
    assert headings[:3] == ["Pricing", "Pricing > Plans", "Pricing > Plans > Power Pro"]
    assert all(len(t) <= core.MAX_CHARS for _, t in chunks)
    assert sum(1 for h in headings if h == "Pricing > Long") >= 4
    assert "# Pricing" not in chunks[0][1]            # the H1 is the title, not content


def test_placeholders_block_approval():
    core.check_approvable("A real answer.")
    for body in (f"## Q?\n\n{core.ANSWER_NEEDED}", "Refunds: [DECIDE: days]", "DRAFT, unconfirmed: x",
                 f"Answer.\n\n{core.OWNER_NOTE} check with legal"):
        with pytest.raises(KnowledgeError):
            core.check_approvable(body)


def test_gap_doc_and_markdown_round_trip():
    doc = core.gap_doc("do you refund unused passes")
    assert doc.title == "do you refund unused passes?" and doc.audience == "public" and doc.topic == "support"
    again = core.build_doc(core.to_markdown(doc))
    assert (again.title, again.audience, again.topic, again.body) == (doc.title, doc.audience, doc.topic, doc.body)
    assert core.doc_path(doc) == "support/do-you-refund-unused-passes.md"
    assert core.doc_path(doc, "Plans & Prices.md") == "support/plans-prices.md"


def test_vault_article_import_shape():
    from app.knowledge.vault_import import article_doc
    doc = article_doc({"id": "kv-1", "category": "support", "title": "Refund policy", "question": "Do you refund?",
                       "content": "", "reviewNotes": "Terms only cover annual plans.", "sources": ["terms page"]})
    assert doc.audience == "public" and doc.topic == "support" and doc.source == "terms page"
    assert core.ANSWER_NEEDED in doc.body and core.OWNER_NOTE in doc.body
    lead = article_doc({"id": "kv-9", "category": "leadgen", "title": "ICP", "content": "Remodelers."})
    assert lead.audience == "internal" and lead.topic == "sales"


# ── Database flow ───────────────────────────────────────────────────────────

DB_URL = os.getenv("KB_TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(not DB_URL, reason="KB_TEST_DATABASE_URL not set")


def _fake_vector(text: str):
    # Deterministic stand-in for OpenAI embeddings: similar texts share words, so share dimensions.
    v = [0.0] * core.EMBED_DIMS
    for word in text.lower().split():
        v[int(hashlib.md5(word.encode()).hexdigest(), 16) % core.EMBED_DIMS] += 1.0
    return v


@pytest.fixture
def kb(monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from app.knowledge import store

    engine = create_async_engine(DB_URL, poolclass=__import__("sqlalchemy.pool", fromlist=["NullPool"]).NullPool)
    maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(store, "_session", lambda: maker())
    monkeypatch.setattr(store, "_READY", {"at": 0.0, "ok": False})

    async def reset():
        async with maker() as db:
            await db.execute(text("truncate kb.chunks, kb.document_versions, kb.documents restart identity cascade"))
            await db.commit()
    asyncio.run(reset())
    return store


def run(coro):
    return asyncio.run(coro)


@needs_db
def test_lifecycle_only_approved_public_docs_are_served(kb, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert run(kb.status())["ready"] is True

    pub = core.build_doc("---\ntitle: Plans\naudience: public\ntopic: pricing\n---\n## Power Pro\n"
                         "Power Pro costs $20.99 a month and includes unlimited projects.\n", today=TODAY)
    internal = core.build_doc("---\ntitle: Margins\naudience: internal\ntopic: sales\n---\n"
                              "Power Pro gross margin target is internal only.\n", today=TODAY)
    d_pub, outcome = run(kb.save_upload(pub, "pricing/plans.md", "owner@example.com"))
    d_int, _ = run(kb.save_upload(internal, "sales/margins.md", "owner@example.com"))
    assert outcome == "created" and d_pub["status"] == "draft" and d_pub["chunkList"] == []

    # Drafts are never served
    assert run(kb.search("Power Pro price", "internal"))["results"] == []
    assert run(kb.matching_drafts("how much is power pro"))[0]["title"] == "Plans"

    run(kb.approve(d_pub["id"], "owner@example.com"))
    run(kb.approve(d_int["id"], "owner@example.com"))
    public = run(kb.search("power pro price per month", "public"))
    assert public["mode"] == "keyword"
    assert [r["path"] for r in public["results"]] == ["pricing/plans.md"]       # internal never leaks
    internal_view = {r["path"] for r in run(kb.search("power pro", "internal"))["results"]}
    assert internal_view == {"pricing/plans.md", "sales/margins.md"}

    # Same upload again changes nothing; a new version goes back to draft and stops being served
    assert run(kb.save_upload(pub, "pricing/plans.md", "owner@example.com"))[1] == "unchanged"
    edited = run(kb.update(d_pub["id"], {"body": "## Power Pro\nPower Pro costs $24.99 a month."}, "owner@example.com"))
    assert edited["status"] == "draft" and edited["approved_by"] is None
    assert run(kb.search("power pro", "public"))["results"] == []
    approved = run(kb.approve(d_pub["id"], "second@example.com"))
    assert approved["approved_by"] == "second@example.com"
    assert "$24.99" in run(kb.search("power pro", "public"))["results"][0]["content"]
    assert [v["action"] for v in approved["versions"]] == ["approved", "edited", "approved", "uploaded"]

    # Retire unserves; restore brings back a draft
    run(kb.set_status(d_pub["id"], "retired", "owner@example.com"))
    assert run(kb.search("power pro", "public"))["results"] == []
    assert run(kb.set_status(d_pub["id"], "draft", "owner@example.com"))["status"] == "draft"
    counts = run(kb.status())["counts"]
    assert counts == {"draft": 1, "approved": 1}


@needs_db
def test_placeholder_docs_cannot_be_approved(kb):
    gap = core.gap_doc("Do you refund unused passes?")
    saved, _ = run(kb.save_upload(gap, "gaps/refunds.md", "agent"))
    with pytest.raises(KnowledgeError, match="ANSWER NEEDED"):
        run(kb.approve(saved["id"], "owner"))
    assert run(kb.get_doc(saved["id"]))["status"] == "draft"


@needs_db
def test_hybrid_search_and_reindex(kb, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    doc = core.build_doc("---\ntitle: Contractor verification\naudience: public\ntopic: product\n---\n"
                         "Every contractor in the directory has a checked license and insurance.\n", today=TODAY)
    saved, _ = run(kb.save_upload(doc, "product/verification.md", "owner"))
    run(kb.approve(saved["id"], "owner"))
    assert run(kb.status())["unembedded"] == 1

    async def fake_embed(texts):
        return [_fake_vector(t) for t in texts]
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(core, "embed", fake_embed)
    assert run(kb.reindex("owner")) == {"embedded": 1}
    assert run(kb.status())["unembedded"] == 0
    res = run(kb.search("is every contractor license checked", "public"))
    assert res["mode"] == "hybrid" and res["results"][0]["path"] == "product/verification.md"


@needs_db
def test_support_agent_uses_the_knowledge_base(kb, monkeypatch):
    from app.agents import runtime

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    doc = core.build_doc("---\ntitle: Cancelling\naudience: public\ntopic: billing\n---\n## How do I cancel?\n"
                         "Open Settings, then Billing, then Cancel plan. You keep access until the period ends.\n",
                         today=TODAY)
    saved, _ = run(kb.save_upload(doc, "billing/cancel.md", "owner"))
    run(kb.approve(saved["id"], "owner"))
    run(kb.save_upload(core.gap_doc("Do you refund a cancelled plan?"), "gaps/refund.md", "agent"))

    articles, unconfirmed = run(runtime._support_knowledge("How do I cancel my plan and get a refund?"))
    assert articles and articles[0]["title"] == "Cancelling > How do I cancel?"
    assert "Settings, then Billing" in articles[0]["content"]
    assert [u["title"] for u in unconfirmed] == ["Do you refund a cancelled plan?"]
    assert unconfirmed[0]["source"] == "kb"
