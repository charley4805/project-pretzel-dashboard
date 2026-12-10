import { type NextRequest, NextResponse } from 'next/server';
import { getToken } from 'next-auth/jwt';
import { DEV_EMAIL, devBypass, isAllowedAdmin } from '@/lib/admin-allowlist';

/**
 * Server-side proxy to the FastAPI admin API.
 *
 *   browser ──session cookie──▶ /api/backend/api/admin/... ──Bearer ADMIN_API_TOKEN──▶ BACKEND_URL/api/admin/...
 *
 * The service token never reaches the browser. The signed-in admin's email is
 * forwarded as X-Admin-Email for audit fields ("approved by").
 *
 * Env (server-only): BACKEND_URL, ADMIN_API_TOKEN, NEXTAUTH_SECRET.
 */
export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

const BACKEND_URL = (process.env.BACKEND_URL ?? process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000').replace(/\/$/, '');
const MUTATING = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

async function currentAdmin(req: NextRequest): Promise<string | null> {
  if (devBypass()) return DEV_EMAIL;
  const token = await getToken({ req, secret: process.env.NEXTAUTH_SECRET });
  return token && isAllowedAdmin(token.email) ? (token.email as string) : null;
}

function sameOrigin(req: NextRequest): boolean {
  // Session cookies are SameSite=Lax already; this also refuses cross-site
  // POSTs from browsers that send an Origin header.
  const origin = req.headers.get('origin');
  if (!origin) return true;
  const host = req.headers.get('x-forwarded-host') ?? req.headers.get('host');
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}

async function proxy(req: NextRequest, { params }: { params: { path: string[] } }) {
  const email = await currentAdmin(req);
  if (!email) return NextResponse.json({ detail: 'Sign in required' }, { status: 401 });
  if (MUTATING.has(req.method) && !sameOrigin(req)) {
    return NextResponse.json({ detail: 'Cross-site request refused' }, { status: 403 });
  }

  const path = params.path.join('/');
  // Only the admin API is reachable through here; no open proxy.
  if (!path.startsWith('api/admin/') || path.includes('..')) {
    return NextResponse.json({ detail: 'Not found' }, { status: 404 });
  }
  const serviceToken = process.env.ADMIN_API_TOKEN;
  if (!serviceToken && !devBypass()) {
    return NextResponse.json({ detail: 'Dashboard is missing ADMIN_API_TOKEN' }, { status: 503 });
  }

  const headers: Record<string, string> = { 'X-Admin-Email': email };
  if (serviceToken) headers.Authorization = `Bearer ${serviceToken}`;
  const contentType = req.headers.get('content-type');
  if (contentType) headers['Content-Type'] = contentType;

  let upstream: Response;
  try {
    upstream = await fetch(`${BACKEND_URL}/${path}${req.nextUrl.search}`, {
      method: req.method,
      headers,
      body: MUTATING.has(req.method) ? await req.arrayBuffer() : undefined,
      cache: 'no-store',
      signal: AbortSignal.timeout(120_000), // agent calls can take a while
    });
  } catch {
    return NextResponse.json({ detail: 'Agent backend unreachable' }, { status: 502 });
  }

  return new NextResponse(upstream.body, {
    status: upstream.status,
    headers: { 'Content-Type': upstream.headers.get('content-type') ?? 'application/json', 'Cache-Control': 'no-store' },
  });
}

export { proxy as GET, proxy as POST, proxy as PUT, proxy as PATCH, proxy as DELETE };
