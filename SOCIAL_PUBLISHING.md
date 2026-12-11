# Social Publishing & Marketing Autopilot

The social agent already wrote posts. This adds the other half: approve them, send
them to the networks on a schedule, confirm they went live, and measure the
traffic each post drives.

## Architecture

```
 ┌──────────── Dashboard (Next.js) ─ Social Hub → Publishing tab ─────────────┐
 │  autopilot toggle · approval queue · scheduled/published · traffic/post   │
 └───────────────▲───────────────────────────────┬────────────────────────────┘
                 │ /api/admin/agents/social/*    │ approve / cancel / run
 ┌───────────────┴──── FastAPI (this backend) ───▼────────────────────────────┐
 │ social_ops.autopilot_tick ─▶ runtime.generate_post (Claude, brand voice,  │
 │   every 15 min                 prohibited-word screen) ─▶ track_post (UTM)│
 │ social_ops.approve_post ─▶ publisher.PostizPublisher ──────────┐          │
 │ /api/hooks/postiz ◀── publish results (+ /social/sync poll)      │          │
 │ /social/attribution ◀── analytics_events (utm_content = post id)│          │
 └─────────────────────────────────────────────────────────────────┼──────────┘
                                                                   ▼
                    Postiz (self-hosted or cloud): OAuth, queues, retries,
                    per-network rules ──▶ X · LinkedIn · Instagram · Facebook …
```

Why Postiz rather than calling X/LinkedIn directly: per-network OAuth, token
refresh, media upload and validation take months to build and maintain. Postiz
is open source (AGPL), self-hostable, covers ~30 networks, and has a public API
we drive from here. Our code only knows `PostizPublisher`, so swapping to another
rail (Ayrshare, Late, direct APIs) means writing one class.

## Repos evaluated

| Repo | What it is | Verdict |
|---|---|---|
| [gitroomhq/postiz-app](https://github.com/gitroomhq/postiz-app) | Self-hosted scheduler, public API, webhooks, MCP server, ~30 networks | **Used as the publishing rail** |
| [langchain-ai/social-media-agent](https://github.com/langchain-ai/social-media-agent) | LangGraph (TypeScript) URL → X/LinkedIn post with human approval | Good reference design; would be a second agent runtime next to ours. We copied the pattern (draft → human approve → schedule), not the code |
| CrewAI marketing examples | Multi-agent content crews | Generate content only; no publishing, scheduling or attribution |
| [inovector/mixpost](https://github.com/inovector/mixpost) | Laravel scheduler | Fine alternative to Postiz; weaker API |

## Setup (about 30 minutes)

1. **Run Postiz.** Either Postiz Cloud, or self-host on Railway from the Postiz
   docker image (needs Postgres + Redis; recent versions also run a Temporal-based
   orchestrator, so check its docker-compose for the current service list).
2. **Connect channels** in Postiz: X, LinkedIn page, etc. Each network still
   needs its own developer app (X API access is paid for posting volume).
3. **API key:** Postiz → Settings → Public API. Set on the dashboard backend:
   `POSTIZ_API_KEY`, `POSTIZ_API_URL` (self-hosted: `https://<postiz-backend>/public/v1`).
4. **Webhook:** set `POSTIZ_WEBHOOK_SECRET`, then in Postiz → Settings → Webhooks add
   `https://<dashboard-api>/api/hooks/postiz?token=<secret>` (outside `/api/admin`, so it needs no admin token).
   Without it, `POST /social/sync` (also run by the autopilot loop) polls instead.
5. **Attribution:** the Pretzel app must store `utm_*` query params in
   `analytics_events.metadata` (the Marketing page already reads `utm_source`).
6. Open **Social Hub → Publishing**, check the rail shows *Postiz live* with your
   networks, approve one post manually, then turn on autopilot.

## Safety rails (all enforced server-side)

- Default `publishMode = approval`: nothing posts without a human click.
- Auto mode never publishes a post with prohibited words or template (non-LLM) text.
- Edited text is re-screened and length-checked (X counts links as 23 chars).
- Autopilot: weekly quota, minimum spacing, and stops drafting when 3 drafts are unreviewed.
- Instagram posts without media are skipped with a reason, not failed silently.
- No `POSTIZ_API_KEY` = dry run, labeled in the UI and on every record.

## API

| Method | Path (`/api/admin/agents/social/…`) | Purpose |
|---|---|---|
| GET | `/posts?status=` | Posts with lifecycle state |
| POST | `/posts/{id}/approve` | `{scheduledFor?, publishNow?, variants?}`; default = next free slot |
| POST | `/posts/{id}/cancel` · `/reject` | Pull from queue / discard |
| GET | `/publisher` · `/channels` | Rail status, connected networks |
| POST | `/sync` | Pull publish results from Postiz |
| POST | `/api/hooks/postiz?token=` (not under `/social`) | Postiz publish callback |
| GET/POST | `/autopilot` · `/autopilot/run?force=` | Status / run one planning step (cron uses `force=false`) |
| GET | `/attribution?days=30` | Visits + signups per post from UTM data |

Autopilot settings live in the social agent config (`publishMode`, `landingUrl`,
`trackedDomains`, `utmCampaign`, `autopilot.{enabled,postsPerWeek,platforms,postingHoursUtc,topics}`)
and are editable from the Publishing tab.

## Known limits / next steps

- Every `/api/admin` route requires the dashboard admin session (PR #20). The Postiz webhook
  lives at `/api/hooks/postiz`, outside that, and is checked with its own shared secret.
- Posts and autopilot state are saved to `SOCIAL_STATE_PATH` (default: `social-state.json`
  next to `AGENT_CONFIG_PATH`, i.e. the `/data` volume on Railway), so redeploys keep the
  queue. It's a JSON file, not Postgres: fine for one replica and a few posts a day.
- The in-process loop assumes one replica; with more, use the cron endpoint.
- Engagement (replies/mentions) is still sample data. Postiz exposes comments per
  post; wiring that into the Engagement tab is the natural follow-up.

## Running costs

What this feature adds to the bill, and how to keep it near zero:

| Item | Cost driver | Cheapest setting |
|---|---|---|
| Claude calls | One call per drafted post (~1.5k input + ~0.5k output tokens) | Social agent on Claude Haiku 5.5 in Settings ($0.10 / $0.50 per M tokens, vs $4 / $20 for Opus 5.5). At 5 posts/week that is about 1 cent a month on Haiku and about 35 cents on Opus (more if Opus thinks at length). |
| Autopilot loop | Wakes every 15 min; calls Claude only when a post is due, Postiz only when something is scheduled | Defaults are fine. No LLM spend while autopilot is off. |
| Dashboard polling | Each open tab polls the API | Polls pause in hidden tabs; 30–120s intervals. |
| Postiz | Hosting (self-hosting runs the app plus Postgres and Redis, and recent versions also need Temporal) or a cloud plan | For a handful of posts a week, a cloud plan is cheaper than self-hosting on Railway. |
| Storage | One small JSON file on the existing volume | Capped at 500 posts. |

