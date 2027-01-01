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

## Direct LinkedIn (no Postiz) — the cheapest rail

`SOCIAL_PUBLISHER=linkedin` posts straight to LinkedIn's REST Posts API with your own
token. Nothing extra to host or pay for. It posts **LinkedIn only**; X/Instagram variants
are skipped with a reason shown on the post.

1. In the LinkedIn developer portal, create an app and add **Share on LinkedIn**
   (scope `w_member_social`, posts as you). To post as the company page instead you need
   the **Community Management API** product (`w_organization_social`) and an admin on the page.
2. Generate an access token with that scope (the portal's OAuth token tool works). Member
   tokens last **60 days**; self-serve apps don't get refresh tokens, so plan to renew it.
3. On the Railway backend set:

   | Variable | Value |
   |---|---|
   | `SOCIAL_PUBLISHER` | `linkedin` (opt-in: without it approved posts stay dry-run) |
   | `LINKEDIN_ACCESS_TOKEN` | the token |
   | `LINKEDIN_AUTHOR_URN` | `urn:li:person:<id>` or `urn:li:organization:<id>` (falls back to `LINKEDIN_PERSON_URN`) |
   | `LINKEDIN_TOKEN_EXPIRES_AT` | optional ISO date; the Publishing tab warns 7 days before |
   | `LINKEDIN_API_VERSION` | optional, default `202611`; bump when LinkedIn retires it (you'll see a 426) |

4. Open **Social Hub → Publishing**: the rail shows *LinkedIn (direct) · live* and the
   author. Approve one post with **Publish now** and check it on LinkedIn.

How scheduling works: LinkedIn has no scheduling API, so a scheduled post waits in the
dashboard (saved on the volume) and the backend loop sends it at its time, waking exactly
when the next post is due. Each send is recorded as `publishing` on disk *before* the API
call; if the call times out or the server dies mid-send, the post is marked failed with
"check LinkedIn before retrying" and is never re-sent automatically. Links get no preview
card (text with clickable link only).

## Direct X (no Postiz)

`SOCIAL_PUBLISHER=x` posts the X variant through the X API v2 (`POST /2/tweets`) as the
connected account. `SOCIAL_PUBLISHER=linkedin,x` (alias `direct`) runs both rails: each
platform's variant goes to its own API, and a platform that fails or has no credentials is
recorded on the post as skipped/failed instead of blocking the other.

**OAuth 2.0 (all apps; the only option for apps created on or after 1 Dec 2026)**

1. console.x.com → the app → **User authentication settings → Set up**:
   - App permissions: **Read and write**
   - Type of App: **Web App, Automated App or Bot** (confidential client)
   - Callback URI: `https://<backend>/api/hooks/x/oauth/callback` (exact match;
     Settings → Connections shows the one this deploy expects)
   - Website URL: your site
2. Save, then copy the **OAuth 2.0 Client ID and Client Secret** (shown once; regenerate
   under Keys and tokens if lost) into `X_CLIENT_ID` / `X_CLIENT_SECRET` on the backend.
3. Dashboard → Settings → Connections → X → **Connect X account**, signed in to x.com as the
   account that should post, and approve. Scopes: `tweet.read tweet.write users.read offline.access`.
4. Set `SOCIAL_PUBLISHER=linkedin,x`.

Access tokens last ~2 hours and the backend refreshes them itself. X rotates the refresh
token on every refresh, so the pair lives in `x-oauth-state.json` on the volume (next to
`AGENT_CONFIG_PATH`), never in an env var. If the file is lost or X revokes access, the
card turns red with "Reconnect the X account": press Connect again.

**OAuth 1.0a (apps created before Dec 2026)**: set App permissions = Read and write
*before* generating the Access Token and Secret (tokens minted while read-only stay
read-only: `403` on every post), then set `TWITTER_API_KEY`, `TWITTER_API_SECRET`,
`TWITTER_ACCESS_TOKEN`, `TWITTER_ACCESS_TOKEN_SECRET`. A connected OAuth 2.0 account wins
when both are present.

**Cost.** X API is pay-per-use: about $0.015 per post, $0.20 per post containing a URL,
$0.01 per reply. Set a spending limit in the console (Billing → Credits); out of credits,
X answers `402` and the post shows that reason.

The same connection lets a person send the Engagement Agent's drafted replies to mentions from
**Social Hub → Engagement**. Replies are never sent automatically: X's automation rules
forbid unsolicited automated replies, and accounts that do it lose reach or get suspended.

## Setup with Postiz (multi-network)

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
- No publisher configured = dry run, labeled in the UI and on every record. LinkedIn direct
  posting needs an explicit `SOCIAL_PUBLISHER=linkedin`.
- A send that may or may not have reached the network is never retried automatically.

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
- Engagement reads real X mentions (bearer token) and sends human-approved replies (user
  keys). LinkedIn comments are read from LinkedIn's notification emails and answered
  by hand; see *Reply requests* in SLACK_APPROVALS.md.

## Posts stay about the product

`backend/app/agents/capabilities.py` lists what the app does and doesn't do, read from its code. Every
post and reply is written from it: a situation from a real job, then how Pretzel handles it. The agent
names the capability each draft rests on. A draft that isn't about something Pretzel does is rewritten
once; if it still isn't, it can't be approved until someone edits it. When the topic needed a missing
feature, the Slack card notes it as a feature idea. Update the list when a feature ships.

The one exception is a **feature question** (post type `feature_question`): it says Pretzel doesn't do
something yet and asks readers what they would need. One in five autopilot posts on the regular topics is
one (campaign posts aren't). It never promises the feature and always waits for a person, even in auto mode.

## Running costs

What this feature adds to the bill, and how to keep it near zero:

| Item | Cost driver | Cheapest setting |
|---|---|---|
| Claude calls | One call per drafted post (~1.5k input + ~0.5k output tokens) | Social agent on Claude Haiku 5.5 in Settings ($0.10 / $0.50 per M tokens, vs $4 / $20 for Opus 5.5). At 5 posts/week that is about 1 cent a month on Haiku and about 35 cents on Opus (more if Opus thinks at length). |
| Autopilot loop | Wakes every 15 min; calls Claude only when a post is due, Postiz only when something is scheduled | Defaults are fine. No LLM spend while autopilot is off. |
| Dashboard polling | Each open tab polls the API | Polls pause in hidden tabs; 30–120s intervals. |
| Publishing rail | Direct LinkedIn: $0. Postiz: hosting (app + Postgres + Redis, recent versions also Temporal) or a cloud plan | Use `SOCIAL_PUBLISHER=linkedin` unless you need X/Instagram. |
| Storage | One small JSON file on the existing volume | Capped at 500 posts. |

