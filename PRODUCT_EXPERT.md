# Product expert

One agent every other agent asks about Project Pretzel.

```
 Claude Code / Desktop ──MCP──┐
 other services ───────REST───┼─▶ /api/expert ─▶ charter + company facts + approved knowledge ─▶ Claude
 dashboard agents ──in-process┘        │
                                       ├─ ask:   answered | partial | unknown | declined, with citations
                                       └─ check: aligned | revise | blocked | unverified, with fixes
```

## Deploy

1. On the dashboard backend (Railway), set `ANTHROPIC_API_KEY`, `DATABASE_URL` (already used by
   Agents → Knowledge) and two new keys, each from `openssl rand -hex 32`:
   `EXPERT_KEY_PUBLIC`, `EXPERT_KEY_INTERNAL`.
2. Deploy. There is no schema change.
3. Smoke test against the backend's own URL (the frontend only proxies `/api/admin` and `/api/auth`):

```bash
curl -sS -X POST "$BACKEND_URL/api/expert/ask" -H "Authorization: Bearer $EXPERT_KEY_PUBLIC" -H "Content-Type: application/json" -d '{"question":"How do I cancel my subscription?"}'
```

## Connect an agent

```bash
claude mcp add --transport http pretzel-expert "$BACKEND_URL/api/expert/mcp" --header "Authorization: Bearer $EXPERT_KEY_INTERNAL"
```

Tools: `ask_product_expert`, `check_alignment`. Paste this into the calling agent's instructions:

> Before stating anything about Project Pretzel, call ask_product_expert. If it says unknown, do not guess.
> Before publishing, sending or changing anything that touches the product, call check_alignment and
> proceed only on "aligned".

REST: `POST /api/expert/ask {question, audience?, context?}` and
`POST /api/expert/check {draft, kind?, audience?, context?}`.

## What it knows

Only the fact sheet (Settings → Company facts) and **approved** documents in Agents → Knowledge.
Audience `public` (the default) sees public documents only. To make it smarter, approve more
documents; its `gaps` field tells you which are missing. While the knowledge base is under
`EXPERT_MAX_CONTEXT_CHARS` it reads all of it, so it needs no embeddings key.

## Limits

- Advisory: it cannot stop an external agent that ignores it. Inside the dashboard,
  `EXPERT_GATE=true` checks these, at one extra model call per draft:

  | Draft | When the expert does not say `aligned` |
  |---|---|
  | Auto-mode social post, cold email | waits for a person |
  | Support reply asked to send | not sent; kept as a draft |
  | Support reply draft, X comment reply | warning shown next to the draft |

  It never blocks a person from sending what they have read. Posts and emails in approval mode are
  only checked when `QUALITY_REVIEW_ALL=true` is also set.
- Rate limits are in memory, per backend process.
- Figures are matched by number, not meaning: a right number on the wrong thing is left to the model.

## Debug

| Symptom | Cause |
| --- | --- |
| 401 | Key unset, shorter than 32 characters, or wrong |
| 403 | Public key asking for `internal` |
| 429 | `EXPERT_RATE_PER_MINUTE` or `EXPERT_DAILY_LIMIT` |
| 503 | No Anthropic credentials, or `AGENT_ENABLE_LLM=false` |
| `knowledge: "facts-only"` | Database unreachable or `kb` schema missing; see `warning` |
| Everything `unknown` | Documents are drafts, or are `internal` and you asked as `public` |
