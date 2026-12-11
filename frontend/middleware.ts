import { NextResponse, type NextRequest } from 'next/server';

/**
 * Page gate: no session cookie, no dashboard. This only checks that a cookie
 * exists, which keeps signed-out visitors off the pages. The real check is on
 * the API, which verifies the signature on every request; a stale or forged
 * cookie gets a 401 there and lib/backend.ts sends the user back to /login.
 */
const COOKIE = 'pp_session';

export function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl;
  const hasSession = Boolean(req.cookies.get(COOKIE)?.value);

  if (pathname === '/login') {
    return NextResponse.next();
  }
  if (!hasSession) {
    const url = req.nextUrl.clone();
    url.pathname = '/login';
    url.search = pathname === '/' ? '' : `?next=${encodeURIComponent(pathname + search)}`;
    return NextResponse.redirect(url);
  }
  return NextResponse.next();
}

export const config = {
  // Everything except the API proxy, Next internals and static files.
  matcher: ['/((?!api/|_next/|favicon.ico|.*\\.(?:png|jpg|jpeg|svg|gif|webp|ico|txt|xml)$).*)'],
};
