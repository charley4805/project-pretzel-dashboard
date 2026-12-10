/**
 * The browser never talks to the Railway API directly. These rewrites proxy
 * /api/admin/* and /api/auth/* through the dashboard's own origin, so the
 * HttpOnly session cookie the API sets is first-party (no third-party-cookie
 * blocking, no tokens in localStorage, no CORS).
 *
 * BACKEND_URL is read at build time. NEXT_PUBLIC_API_URL is still honored so
 * existing Vercel settings keep working.
 */
const BACKEND_URL = (process.env.BACKEND_URL || process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000').replace(/\/$/, '');

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: 'standalone',
  async rewrites() {
    return [
      { source: '/api/admin/:path*', destination: `${BACKEND_URL}/api/admin/:path*` },
      { source: '/api/auth/:path*', destination: `${BACKEND_URL}/api/auth/:path*` },
    ];
  },
};

module.exports = nextConfig;
