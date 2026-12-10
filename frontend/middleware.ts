import { NextResponse, type NextRequest } from 'next/server';
import { getToken } from 'next-auth/jwt';
import { devBypass, isAllowedAdmin } from '@/lib/admin-allowlist';

/**
 * Gate every page and the /api/backend proxy behind a signed-in admin.
 * Pages redirect to /login; API calls get a 401 JSON the client can act on.
 * The allowlist is re-checked on every request, so removing someone from
 * ADMIN_EMAILS locks them out without waiting for their session to expire.
 */
export async function middleware(req: NextRequest) {
  if (devBypass()) return NextResponse.next();

  const token = await getToken({ req, secret: process.env.NEXTAUTH_SECRET });
  if (token && isAllowedAdmin(token.email)) return NextResponse.next();

  if (req.nextUrl.pathname.startsWith('/api/')) {
    return NextResponse.json({ detail: 'Sign in required' }, { status: 401 });
  }
  const login = new URL('/login', req.url);
  login.searchParams.set('callbackUrl', req.nextUrl.pathname + req.nextUrl.search);
  return NextResponse.redirect(login);
}

export const config = {
  // Everything except the sign-in flow itself and static assets.
  matcher: ['/((?!api/auth|login|_next/static|_next/image|favicon.ico|.*\\.(?:png|svg|jpg|jpeg|gif|webp|ico)$).*)'],
};
