# Dashboard & Admin API Auth

```
 browser ──Google sign-in (allow-listed)──▶ Next.js dashboard
   │ session cookie (httpOnly, 12h)            │ middleware.ts: every page + /api/* needs an admin session
   ▼                                           ▼
 /api/backend/api/admin/...  ──────────▶ app/api/backend/[...path]/route.ts
                                           │ Authorization: Bearer ADMIN_API_TOKEN   (server-side only)
                                           │ X-Admin-Email: <signed-in admin>
                                           ▼
                              FastAPI  /api/admin/*  ── app/auth.py require_admin (401 without token)
                                       /api/hooks/*  ── per-hook secret (Postiz)
                                       /health       ── open
```

- The browser never sees `ADMIN_API_TOKEN` or the FastAPI URL; nothing is `NEXT_PUBLIC_*` any more.
- Allowlist is re-checked on every request, so removing someone from `ADMIN_EMAILS`
  locks them out immediately, not when their session expires.
- Backend fails closed: no `ADMIN_API_TOKEN` (or one under 32 chars) = 503 on every admin route.
- Audit: "approved by" on social posts comes from `X-Admin-Email`, which the backend
  trusts only on requests carrying the service token. The request body can't set it.
- The proxy only forwards `api/admin/*`, rejects cross-site writes, and wildcard CORS is gone.

## Setup

1. **Generate secrets** (twice: one token, one NextAuth secret):
   `python -c "import secrets;print(secrets.token_urlsafe(48))"`
2. **Google OAuth client** (Google Cloud Console → APIs & Services → Credentials →
   OAuth client ID → Web application). Authorized redirect URI:
   `https://<dashboard-domain>/api/auth/callback/google` (add `http://localhost:3000/...` for dev).
   If the consent screen is "Internal" to the projectpretzel.org Workspace, outsiders can't even start sign-in.
3. **Backend service (Railway `project-pretzel-dashboard`, root `/backend`)**: `ADMIN_API_TOKEN`, `POSTIZ_WEBHOOK_SECRET`, `ENVIRONMENT=production`.
4. **Dashboard frontend (Vercel `p_p_dashboard`)**: `ADMIN_API_TOKEN` (same value), `BACKEND_URL`,
   `NEXTAUTH_URL`, `NEXTAUTH_SECRET`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`,
   `ADMIN_EMAIL_DOMAINS` and/or `ADMIN_EMAILS`. Remove `NEXT_PUBLIC_API_URL`.
5. Deploy **both** together: the backend starts refusing tokenless calls the moment it ships.
6. Postiz webhook moves to `https://<api>/api/hooks/postiz?token=<POSTIZ_WEBHOOK_SECRET>`.

Cron jobs or scripts that call the API directly send `Authorization: Bearer $ADMIN_API_TOKEN`.

## Local development

- Backend: `ADMIN_AUTH_DISABLED=true` (refused when `RAILWAY_ENVIRONMENT_NAME`/`ENVIRONMENT` is production).
- Frontend: `AUTH_DEV_BYPASS=true npm run dev` (ignored by `next start` / production builds).
  Playwright sets this automatically.

## Hardening next

- The frontend runs on Vercel, so it must reach the backend's public Railway domain; Railway
  private networking only helps if the frontend moves onto Railway too. Until then the token is
  the backend's gate, so keep it long and rotate it if it ever leaks.
- Rotate `ADMIN_API_TOKEN` by deploying both services with the new value.
- Turn off `/docs` and `/openapi.json` in production if the route map is sensitive.
