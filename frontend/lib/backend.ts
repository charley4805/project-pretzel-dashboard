/**
 * fetch() for dashboard API calls. Paths are same-origin (/api/admin/...) and
 * proxied to the backend by next.config.js, so the session cookie rides along.
 * A 401 means the session expired: send the user to /login and come back after.
 */

export const LOGIN_PATH = '/login';

let redirecting = false;

export function redirectToLogin() {
  if (typeof window === 'undefined' || redirecting) return;
  if (window.location.pathname === LOGIN_PATH) return;
  redirecting = true;
  const next = window.location.pathname + window.location.search;
  window.location.assign(`${LOGIN_PATH}?next=${encodeURIComponent(next)}`);
}

export async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(path, { credentials: 'same-origin', ...init });
  if (res.status === 401) redirectToLogin();
  return res;
}

export interface AdminSession {
  email: string;
  expiresAt: number;
}

async function detail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body.detail === 'string') return body.detail;
  } catch {
    /* non-JSON */
  }
  return res.status >= 500 ? 'The dashboard API is unavailable. Try again shortly.' : res.statusText;
}

export async function login(email: string, password: string): Promise<AdminSession> {
  let res: Response;
  try {
    res = await fetch('/api/auth/login', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    });
  } catch {
    throw new Error('Could not reach the dashboard API.');
  }
  if (!res.ok) throw new Error(await detail(res));
  return res.json();
}

export async function logout(): Promise<void> {
  try {
    await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' });
  } finally {
    window.location.assign(LOGIN_PATH);
  }
}

export async function fetchSession(): Promise<AdminSession | null> {
  try {
    const res = await fetch('/api/auth/me', { credentials: 'same-origin', cache: 'no-store' });
    return res.ok ? res.json() : null;
  } catch {
    return null;
  }
}
