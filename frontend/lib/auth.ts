import type { NextAuthOptions } from 'next-auth';
import GoogleProvider from 'next-auth/providers/google';
import { isAllowedAdmin } from '@/lib/admin-allowlist';

/**
 * Dashboard sign-in: Google, restricted to the admin allowlist.
 *
 * Env (server-only): GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, NEXTAUTH_SECRET, NEXTAUTH_URL,
 * plus ADMIN_EMAILS / ADMIN_EMAIL_DOMAINS (see lib/admin-allowlist.ts).
 */
const workspaceDomain = (process.env.ADMIN_EMAIL_DOMAINS ?? '').split(',')[0]?.trim();

export const authOptions: NextAuthOptions = {
  providers: [
    GoogleProvider({
      clientId: process.env.GOOGLE_CLIENT_ID ?? '',
      clientSecret: process.env.GOOGLE_CLIENT_SECRET ?? '',
      // `hd` only pre-selects the Workspace account in Google's picker; the
      // allowlist check below is what actually enforces access.
      authorization: { params: { prompt: 'select_account', ...(workspaceDomain ? { hd: workspaceDomain } : {}) } },
    }),
  ],
  session: { strategy: 'jwt', maxAge: 12 * 60 * 60 }, // re-auth twice a day
  pages: { signIn: '/login', error: '/login' },
  callbacks: {
    async signIn({ profile }) {
      const p = profile as { email?: string; email_verified?: boolean } | undefined;
      return !!p?.email_verified && isAllowedAdmin(p.email);
    },
    async jwt({ token, profile }) {
      if (profile?.email) token.email = profile.email.toLowerCase();
      return token;
    },
  },
};
