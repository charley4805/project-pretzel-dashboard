---
title: "Ecosystem architecture (team)"
audience: internal
status: draft
topic: ops
owner: "owner to confirm"
source: "code of project-pretzel, PretzelKnot, project-pretzel-dashboard"
updated: 2026-12-26
review_by: 2027-03-26
---
## What are the pieces?
| Piece | Repository | Stack | Runs on |
| --- | --- | --- | --- |
| Pretzel.io app and API | project-pretzel | Next.js (also Capacitor mobile, com.projectpretzel.app), FastAPI | Vercel and Railway, Supabase Postgres |
| Pretzel MCP server | project-pretzel/agent-mcp | Python, read-only adapter over /api/agent/v1 | Railway |
| Knot and projectpretzel.org | PretzelKnot | Next.js, ASP.NET Core (.NET 8) | Vercel and Railway, Postgres |
| Admin dashboard and agents | project-pretzel-dashboard | Next.js, FastAPI | Vercel and Railway |

## How do the pieces connect?
Knot sells plans through Stripe and writes entitlements to Pretzel.io. Pretzel.io sends signed rating events to Knot. The dashboard reads both, and runs the support, social and lead agents and the product expert.

## Which AI providers are used?
Pretzel.io uses OpenAI (assistant and estimates). The Knot website chat uses Groq with a hard-coded prompt. The dashboard agents use Claude, with OpenAI embeddings for knowledge search when a key is set.

## What are the rules for changing things?
Schema changes to Pretzel.io go through Alembic. Production data, infrastructure and secrets need the owner's explicit go-ahead.
