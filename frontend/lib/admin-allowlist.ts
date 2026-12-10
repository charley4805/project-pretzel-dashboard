/**
 * Who may use the dashboard. Edge-safe (used by middleware and the API proxy).
 *
 *   ADMIN_EMAILS         comma-separated exact addresses, e.g. "ops@projectpretzel.org,me@gmail.com"
 *   ADMIN_EMAIL_DOMAINS  comma-separated Google Workspace domains, e.g. "projectpretzel.org"
 *
 * Both empty = nobody gets in (fail closed).
 */
const list = (v?: string) =>
  (v ?? '')
    .split(',')
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);

export function isAllowedAdmin(email?: string | null): boolean {
  if (!email) return false;
  const e = email.trim().toLowerCase();
  if (list(process.env.ADMIN_EMAILS).includes(e)) return true;
  const domain = e.split('@')[1];
  return !!domain && list(process.env.ADMIN_EMAIL_DOMAINS).includes(domain);
}

/** Local `next dev` only: skip sign-in. Ignored in production builds/servers. */
export function devBypass(): boolean {
  return process.env.AUTH_DEV_BYPASS === 'true' && process.env.NODE_ENV !== 'production';
}

export const DEV_EMAIL = 'dev@localhost';
