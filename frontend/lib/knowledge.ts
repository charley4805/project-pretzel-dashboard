/**
 * Knowledge base (RAG) client: /api/admin/knowledge on the dashboard backend.
 * Errors throw AgentApiError with the server's `detail`, like the agent client.
 */

import { AgentApiError } from '@/lib/api';
import { redirectToLogin } from '@/lib/backend';

const BASE = '/api/admin/knowledge';

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
      cache: 'no-store',
      credentials: 'same-origin',
    });
  } catch {
    throw new AgentApiError('Dashboard backend unreachable', 0);
  }
  if (res.status === 401) redirectToLogin();
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* non-JSON error body */
    }
    throw new AgentApiError(detail, res.status);
  }
  return res.json() as Promise<T>;
}

const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) });

export type KbAudience = 'public' | 'internal';
export type KbStatus = 'draft' | 'approved' | 'retired';
export const KB_TOPICS = ['product', 'pricing', 'billing', 'support', 'brand', 'sales', 'ops', 'onboarding'] as const;
export type KbTopic = (typeof KB_TOPICS)[number];

export interface KbStatusInfo {
  ready: boolean;
  reason: string;
  embeddings: boolean;
  embedModel: string;
  counts: Partial<Record<KbStatus, number>>;
  chunks: number;
  unembedded: number;
  stale: number;
}

export interface KbDocSummary {
  id: number;
  path: string;
  title: string;
  audience: KbAudience;
  status: KbStatus;
  topic: KbTopic | null;
  owner: string | null;
  source: string | null;
  updated: string | null;
  review_by: string | null;
  version: number;
  created_by: string | null;
  approved_by: string | null;
  approved_at: string | null;
  created_at: string;
  updated_at: string;
  ingested_at: string | null;
  stale: boolean;
  chars?: number;
  chunks?: number;
}

export interface KbDoc extends KbDocSummary {
  body: string;
  markdown: string;
  versions: { version: number; action: string; actor: string | null; title: string; at: string }[];
  chunkList: { ord: number; heading: string; chars: number; embedded: boolean }[];
}

export interface KbUploadResult {
  name: string;
  ok: boolean;
  error?: string;
  outcome?: 'created' | 'updated' | 'unchanged';
  id?: number;
  path?: string;
  status?: KbStatus;
  version?: number;
}

export interface KbDefaults {
  title?: string;
  audience?: KbAudience;
  topic?: KbTopic;
  owner?: string;
  source?: string;
  review_by?: string;
}

export interface KbSearchHit {
  doc_id: number;
  path: string;
  title: string;
  heading: string;
  content: string;
  audience: KbAudience;
  updated: string | null;
  review_by: string | null;
  score: number;
  stale: boolean;
}

export type KbDocPatch = Partial<Pick<KbDoc, 'title' | 'body' | 'audience' | 'topic' | 'owner' | 'source' | 'review_by'>> & {
  approve?: boolean;
};

export const fetchKbStatus = () => request<KbStatusInfo>('/status');
export const fetchKbDocs = (status?: KbStatus, q?: string) => {
  const p = new URLSearchParams();
  if (status) p.set('status', status);
  if (q) p.set('q', q);
  const qs = p.toString();
  return request<KbDocSummary[]>(`/documents${qs ? `?${qs}` : ''}`);
};
export const fetchKbDoc = (id: number) => request<KbDoc>(`/documents/${id}`);
export const uploadKbDocs = (files: { name?: string; text: string }[], defaults: KbDefaults) =>
  post<{ results: KbUploadResult[] }>('/upload', { files, defaults });
export const updateKbDoc = (id: number, patch: KbDocPatch) =>
  request<KbDoc>(`/documents/${id}`, { method: 'PUT', body: JSON.stringify(patch) });
export const approveKbDoc = (id: number) => post<KbDoc>(`/documents/${id}/approve`);
export const retireKbDoc = (id: number) => post<KbDoc>(`/documents/${id}/retire`);
export const restoreKbDoc = (id: number) => post<KbDoc>(`/documents/${id}/restore`);
export const searchKb = (q: string, audience: KbAudience) =>
  request<{ results: KbSearchHit[]; mode: 'hybrid' | 'keyword' | 'none' }>(
    `/search?q=${encodeURIComponent(q)}&audience=${audience}`,
  );
export const reindexKb = () => post<{ embedded: number }>('/reindex');
export const addKbGap = (question: string, topic: KbTopic = 'support') => post<KbDoc>('/gaps', { question, topic });
export const importVaultToKb = () =>
  post<{ imported: number; approved: number; drafts: number; unchanged: number; errors: { title: string; error: string }[] }>(
    '/import-vault',
  );
