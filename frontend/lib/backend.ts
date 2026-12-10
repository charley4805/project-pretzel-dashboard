/**
 * Every browser call to the admin API goes through the same-origin proxy at
 * /api/backend (app/api/backend/[...path]/route.ts), which adds the service
 * token server-side. Never point the browser at the FastAPI URL directly.
 */
export const API_BASE = '/api/backend';
