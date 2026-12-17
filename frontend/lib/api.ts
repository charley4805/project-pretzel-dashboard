/**
 * Agent API client.
 *
 * Two rules every page relies on:
 *  1. Never hand raw backend JSON to a component. `mergeById` overlays server
 *     records onto the page's defaults, so a missing field can't crash a render
 *     (previously `setConversations(data)` blew up on `conv.userName.toLowerCase()`).
 *  2. Agent actions throw `AgentApiError` with the server's `detail`, so the UI can
 *     show *why* an agent didn't run (no API key, rate limit, refusal...).
 */

import { redirectToLogin } from '@/lib/backend';

// Same-origin: next.config.js proxies /api/admin/* to the backend.
const AGENTS = '/api/admin/agents';

export class AgentApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
    this.name = 'AgentApiError';
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${AGENTS}${path}`, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
      cache: 'no-store',
      credentials: 'same-origin',
    });
  } catch {
    throw new AgentApiError('Agent backend unreachable', 0);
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

const post = <T>(path: string, body: unknown) => request<T>(path, { method: 'POST', body: JSON.stringify(body) });

/** Overlay server records onto defaults by id; server-only records are appended. */
export function mergeById<T extends { id: string }>(
  defaults: T[],
  remote: unknown,
  normalize: (raw: Record<string, unknown>, base?: T) => T | null,
): T[] {
  if (!Array.isArray(remote)) return defaults;
  const byId = new Map(defaults.map((d) => [d.id, d]));
  const seen = new Set<string>();
  const out: T[] = [];
  for (const raw of remote) {
    if (!raw || typeof raw !== 'object' || typeof (raw as { id?: unknown }).id !== 'string') continue;
    const id = (raw as { id: string }).id;
    const merged = normalize(raw as Record<string, unknown>, byId.get(id));
    if (merged) {
      out.push(merged);
      seen.add(id);
    }
  }
  // Keep defaults the server doesn't know about (the server only seeds a subset).
  for (const d of defaults) if (!seen.has(d.id)) out.push(d);
  return out;
}

/** Drop null/undefined so they don't overwrite a default value. */
export function defined<T extends Record<string, unknown>>(obj: T): Partial<T> {
  return Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== null && v !== undefined)) as Partial<T>;
}

// ── Types ───────────────────────────────────────────────────

export type RuntimeMode = 'live' | 'template';

export interface RuntimeStatus {
  mode: RuntimeMode;
  model: string | null;
  effort: string;
  reason: string | null;
}

export interface AgentRecord {
  id: string;
  name: string;
  type: 'support' | 'social' | 'leadgen';
  status: 'online' | 'busy' | 'warning' | 'error' | 'offline' | 'idle';
  description?: string;
  handle?: string;
}

export interface ActivityRecord {
  id: string;
  agentId?: string;
  agentType: 'support' | 'social' | 'leadgen';
  agentName: string;
  action: string;
  detail: string;
  timestamp: string;
  badge?: string;
  badgeColor?: string;
}

export interface AgentsOverview {
  agents: AgentRecord[];
  summary: { total: number; online: number; busy: number; warning: number; error: number };
  recent_activity: ActivityRecord[];
  runtime: RuntimeStatus;
}

export interface GenerationMeta {
  source: 'claude' | 'template';
  model: string | null;
}

export interface SupportReplyResult extends GenerationMeta {
  conversationId: string;
  reply: string;
  needsEscalation: boolean;
  escalationReason: string | null;
  sentiment: string | null;
  suggestedStatus: string | null;
  sources: string[];
  /** Vault questions that match this ticket but nobody has confirmed yet (not used in the reply). */
  unconfirmedTopics?: { id: string; title: string }[];
  /** Facts the agent needed that the vault doesn't have, phrased as questions for the owner. */
  knowledgeGaps?: string[];
  sentMessage: Record<string, unknown> | null;
}

export interface LeadScoreResult extends GenerationMeta {
  lead: Record<string, unknown>;
  score: number;
  problemFit: number;
  intentSignals: number;
  profileFit: number;
  accessibility: number;
  recommendedStage: string;
  rationale: string;
  painPoints: string[];
  intentEvidence: string[];
}

export interface OutreachDraft extends GenerationMeta {
  id: string;
  leadId: string;
  channel: string;
  subject: string | null;
  message: string;
}

export interface GeneratedPost extends GenerationMeta {
  id: string;
  platforms: string[];
  variants: Record<string, string>;
  hashtags: string[];
}

// ── Reads ───────────────────────────────────────────────────

export const fetchRuntimeStatus = () => request<RuntimeStatus>('/runtime');
export const fetchAgentsOverview = () => request<AgentsOverview>('/overview');
export const fetchAgentsByType = (type: string) => request<AgentRecord[]>(`/${type}`);
export const fetchSupportConversations = () => request<unknown[]>('/support/conversations');

/** Where the support console's tickets come from (live Gmail or seeded samples). */
export interface SupportSource {
  source: 'gmail' | 'sample';
  configured: boolean;
  connected: boolean;
  account: string | null;
  query: string | null;
  lastSyncAt: string | null;
  lastError: string | null;
  canSend: boolean | null; // null = not known until Google reports the token's scopes
  threadCount: number;
}
export const fetchSupportSource = () => request<SupportSource>('/support/source');
export const syncSupportInbox = () => post<SupportSource>('/support/sync', {});
export const fetchSocialCampaigns = () => request<unknown[]>('/social/campaigns');
export const fetchLeadsPipeline = () => request<unknown[]>('/leads/pipeline');
export type VaultCategory = 'support' | 'social' | 'leadgen' | 'general';
export type VaultStatus = 'verified' | 'needs_review';
export interface VaultArticle {
  id: string;
  category: VaultCategory;
  title: string;
  content: string;
  tags: string[];
  status: VaultStatus;
  question?: string | null;
  updatedAt?: string | null;
  verifiedAt?: string | null;
  /** For the owner only: what to check or decide before confirming. Never shown to the agent. */
  reviewNotes?: string;
  /** Files the draft was written from. */
  sources?: string[];
}
export type VaultArticleInput = Partial<Omit<VaultArticle, 'id' | 'updatedAt' | 'verifiedAt' | 'reviewNotes' | 'sources'>>;

export const fetchKnowledgeVault = () => request<VaultArticle[]>('/vault');
export const createVaultArticle = (body: VaultArticleInput & { title: string }) => post<VaultArticle>('/vault', body);
export const updateVaultArticle = (id: string, body: VaultArticleInput) =>
  request<VaultArticle>(`/vault/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(body) });
export const deleteVaultArticle = (id: string) =>
  request<{ deleted: string }>(`/vault/${encodeURIComponent(id)}`, { method: 'DELETE' });

// ── Agent actions ───────────────────────────────────────────

export interface TranscriptMessage {
  id: string;
  type: 'customer' | 'agent' | 'system';
  content: string;
  timestamp?: string;
  agentName?: string;
}

export const requestSupportReply = (
  conversationId: string,
  opts: { messages?: TranscriptMessage[]; instructions?: string; send?: boolean } = {},
) =>
  post<SupportReplyResult>(`/support/conversations/${encodeURIComponent(conversationId)}/reply`, {
    send: opts.send ?? false,
    instructions: opts.instructions || null,
    messages: opts.messages?.map(({ id, type, content, timestamp, agentName }) => ({ id, type, content, timestamp, agentName })),
  });

export const sendSupportMessage = (conversationId: string, content: string, agentName?: string) =>
  post<TranscriptMessage>(`/support/conversations/${encodeURIComponent(conversationId)}/messages`, { content, agentName });

export const setConversationStatus = (conversationId: string, status: 'active' | 'waiting' | 'resolved' | 'escalated') =>
  post<Record<string, unknown>>(`/support/conversations/${encodeURIComponent(conversationId)}/status`, { status });

export const escalateConversation = (conversationId: string, reason?: string) =>
  post<{ status: string }>('/support/escalate', { conversation_id: conversationId, reason });

export const scoreLead = (lead: { id: string } & Record<string, unknown>) =>
  post<LeadScoreResult>('/leads/score', { lead });

export const draftOutreach = (
  lead: { id: string } & Record<string, unknown>,
  channel: 'email' | 'twitter' | 'linkedin' | 'reddit' | 'dm' = 'email',
  instructions?: string,
) => post<OutreachDraft>('/leads/outreach-draft', { lead, channel, instructions: instructions || null });

export const generateSocialPost = (body: { brief: string; platforms: string[]; postType: string; campaignId?: string }) =>
  post<GeneratedPost>('/social/generate-post', body);

export const updateLeadStage = (leadId: string, stage: string) =>
  request<Record<string, unknown>>(`/leads/${encodeURIComponent(leadId)}/stage`, {
    method: 'PATCH',
    body: JSON.stringify({ stage }),
  });

// ── Agent settings ──────────────────────────────────────────
// Mirrors backend/app/agents/config.py. Temperature is deliberately absent:
// current Claude models reject it; `effort` is the knob that controls depth.

export type AgentKind = 'support' | 'social' | 'leadgen';
export type Effort = 'low' | 'medium' | 'high';

export interface BaseAgentConfig {
  enabled: boolean;
  model: string;
  effort: Effort;
  customInstructions: string;
}

export interface SupportConfig extends BaseAgentConfig {
  kind: 'support';
  autoEscalation: boolean;
  escalationTriggers: string[];
}

export interface SocialConfig extends BaseAgentConfig {
  kind: 'social';
  brandVoice: string;
  brandedHashtags: string[];
  prohibitedWords: string[];
  // Publishing + autopilot (edited from the Social Hub "Publishing" tab)
  publishMode?: 'approval' | 'auto';
  landingUrl?: string;
  trackedDomains?: string[];
  utmCampaign?: string;
  autopilot?: {
    enabled: boolean;
    postsPerWeek: number;
    platforms: string[];
    postingHoursUtc: number[];
    topics: string[];
  };
}

export interface ScoringWeights {
  problemFit: number;
  intentSignals: number;
  profileFit: number;
  accessibility: number;
}

export interface LeadgenConfig extends BaseAgentConfig {
  kind: 'leadgen';
  idealCustomerProfile: string;
  scoringWeights: ScoringWeights;
  qualifyThreshold: number;
}

export interface AgentConfigMap {
  support: SupportConfig;
  social: SocialConfig;
  leadgen: LeadgenConfig;
}

export type AgentConfig = AgentConfigMap[AgentKind];
export type SavedConfig<K extends AgentKind> = AgentConfigMap[K] & { effectiveSystemPrompt: string };

export interface ModelOption {
  id: string;
  label: string;
  description: string;
}

export interface AgentSettingsBundle {
  configs: { [K in AgentKind]: SavedConfig<K> };
  options: { models: ModelOption[]; efforts: Effort[] };
  runtime: RuntimeStatus;
  persistent: boolean;
}

export interface SettingsTestResult extends GenerationMeta {
  output: string;
  systemPrompt: string;
  result: Record<string, unknown>;
}

export const fetchAgentSettings = () => request<AgentSettingsBundle>('/settings');

/** Partial update — send only the fields that changed. 422 carries the validation message. */
export const saveAgentSettings = <K extends AgentKind>(kind: K, patch: Partial<AgentConfigMap[K]>) =>
  request<SavedConfig<K>>(`/settings/${kind}`, { method: 'PUT', body: JSON.stringify(patch) });

export const resetAgentSettings = <K extends AgentKind>(kind: K) =>
  post<SavedConfig<K>>(`/settings/${kind}/reset`, {});

/** Dry run with unsaved edits: nothing is written server-side. */
export const testAgentSettings = <K extends AgentKind>(kind: K, config: Partial<AgentConfigMap[K]>, input?: string) =>
  post<SettingsTestResult>(`/settings/${kind}/test`, { config, input: input || undefined });

// ── Social publishing (LinkedIn direct / Postiz / dry run) + autopilot ─────

export type SocialPostStatus =
  | 'draft' | 'needs_review' | 'scheduled' | 'publishing' | 'published' | 'failed' | 'cancelled' | 'rejected';

export interface SocialPostRecord {
  id: string;
  platforms: string[];
  type: string;
  variants: Record<string, string>;
  hashtags?: string[];
  flaggedWords?: string[];
  status: SocialPostStatus;
  origin?: 'operator' | 'autopilot';
  brief?: string;
  source?: string;
  model?: string | null;
  createdAt?: string;
  scheduledFor?: string | null;
  publishedAt?: string | null;
  approvedBy?: string;
  externalIds?: Record<string, string>;
  releaseUrls?: Record<string, string>;
  platformStatus?: Record<string, string>;
  skippedPlatforms?: Record<string, string>;
  trackedLinks?: string[];
  dryRun?: boolean;
  localSchedule?: boolean;
  outcomeUnknown?: boolean;
  publisher?: string;
  error?: string | null;
}

export interface PublisherStatus {
  provider: 'linkedin' | 'postiz' | 'dry-run';
  label: string;
  live: boolean;
  canSync: boolean;
  author?: string;
  apiVersion?: string;
  tokenExpiresAt?: string | null;
  ok?: boolean;
  reason: string | null;
  baseUrl?: string;
  connectedPlatforms?: string[];
}

export interface PublisherChannel {
  id: string;
  name: string;
  provider: string;
  platform: string | null;
  picture?: string;
  disabled: boolean;
}

export interface AutopilotStatus {
  enabled: boolean;
  publishMode: 'approval' | 'auto';
  postsThisWeek: number;
  postsPerWeek: number;
  awaitingApproval: number;
  nextSlot: string;
  lastRunAt: string | null;
  lastResult: { action: string; reason?: string; postId?: string; topic?: string } | null;
  loop: boolean;
}

export interface AttributionRow {
  postId: string;
  platform: string;
  visits: number;
  signups: number;
  preview?: string | null;
}

export const fetchSocialPosts = (status?: SocialPostStatus) =>
  request<SocialPostRecord[]>(`/social/posts${status ? `?status=${status}` : ''}`);
export const fetchPublisherStatus = () => request<PublisherStatus>('/social/publisher');
export const fetchPublisherChannels = () => request<PublisherChannel[]>('/social/channels');
export const approveSocialPost = (
  id: string,
  body: { scheduledFor?: string; publishNow?: boolean; variants?: Record<string, string> } = {},
) => post<SocialPostRecord>(`/social/posts/${id}/approve`, body);
export const cancelSocialPost = (id: string) => post<SocialPostRecord>(`/social/posts/${id}/cancel`, {});
export const rejectSocialPost = (id: string) => post<SocialPostRecord>(`/social/posts/${id}/reject`, {});
export const syncSocialPosts = () => post<{ changed: number }>('/social/sync', {});
export const fetchAutopilotStatus = () => request<AutopilotStatus>('/social/autopilot');
export const runAutopilot = () => post<AutopilotStatus['lastResult']>('/social/autopilot/run?force=true', {});
export const fetchSocialAttribution = (days = 30) =>
  request<{ connected: boolean; reason?: string; rows: AttributionRow[] }>(`/social/attribution?days=${days}`);

// ── Orchestrator (monthly goal) ─────────────────────────────

export type GoalMetric =
  | 'signups' | 'social_signups' | 'social_visits' | 'paid_subscriptions'
  | 'mrr' | 'knot_contractors' | 'knot_active_listings';

export type PaceStatus = 'early' | 'ahead' | 'on_track' | 'behind' | 'at_risk' | 'achieved' | 'missed' | 'unknown';

export interface GoalInput {
  metric: GoalMetric;
  target: number;
  month?: string | null;
  autoApply: boolean;
  repeat: boolean;
  minPostsPerWeek: number;
  maxPostsPerWeek: number;
  runHourUtc: number;
  notes: string;
}

export interface OrchestratorGoal extends GoalInput {
  month: string;
  baseline?: number | null;
  baselineReason?: string;
  createdAt: string;
  updatedAt: string;
}

export interface GoalPace {
  metric: GoalMetric;
  label: string;
  unit: 'count' | 'usd';
  kind: 'flow' | 'level';
  month: string;
  target: number;
  value: number | null;
  baseline?: number;
  progress: number | null;
  goalAmount: number | null;
  expected: number | null;
  projected: number | null;
  neededPerDay: number | null;
  percentComplete: number | null;
  elapsedFraction: number;
  daysLeft: number;
  daysInMonth: number;
  status: PaceStatus;
}

export type OrchestratorActionType = 'set_cadence' | 'reorder_topics' | 'add_topics' | 'enable_autopilot' | 'operator_task';

export interface OrchestratorAction {
  id: string;
  type: OrchestratorActionType;
  description: string;
  change: Record<string, unknown>;
  autoApplicable: boolean;
  status: 'proposed' | 'applied' | 'dismissed' | 'failed' | 'todo' | 'done';
  appliedAt?: string;
  appliedBy?: string;
  error?: string | null;
}

export interface OrchestratorPlan {
  id: string;
  createdAt: string;
  month: string;
  pace: GoalPace;
  measureError: string | null;
  topics: { topic: string; visits: number; signups: number; posts: number }[];
  topicsError: string | null;
  brief: { summary: string; risks: string[]; topicIdeas: string[]; operatorActions: string[] };
  source: 'claude' | 'template';
  llmError: string | null;
  actions: OrchestratorAction[];
  forced: boolean;
}

export interface GoalMetricOption {
  key: GoalMetric;
  label: string;
  unit: 'count' | 'usd';
  kind: 'flow' | 'level';
  source: string;
  socialLever: boolean;
}

export interface OrchestratorStatus {
  goal: OrchestratorGoal | null;
  pace: GoalPace | null;
  measureError: string | null;
  latestPlan: OrchestratorPlan | null;
  plans: { id: string; createdAt: string; status: PaceStatus; summary: string; actions: number; applied: number }[];
  history: { month: string; metric: GoalMetric; target: number; value: number | null; progress: number | null;
    goalAmount: number | null; status: 'achieved' | 'missed' | 'unknown'; reason: string | null }[];
  metrics: GoalMetricOption[];
  levers: { autopilotEnabled: boolean; postsPerWeek: number; publishMode: 'approval' | 'auto'; topics: number;
    lastCadenceChangeAt: string | null };
  lastRunAt: string | null;
  loop: boolean;
  persistent: boolean;
  runtime: RuntimeStatus;
}

export const fetchOrchestrator = () => request<OrchestratorStatus>('/orchestrator');
export const saveGoal = (goal: GoalInput) =>
  request<OrchestratorStatus>('/orchestrator/goal', { method: 'PUT', body: JSON.stringify(goal) });
export const clearGoal = () => request<OrchestratorStatus>('/orchestrator/goal', { method: 'DELETE' });
export const runOrchestrator = () =>
  post<{ action: string; reason?: string; planId?: string; status?: PaceStatus; actions?: number }>('/orchestrator/run?force=true', {});
export const applyOrchestratorAction = (planId: string, actionId: string) =>
  post<OrchestratorAction>(`/orchestrator/plans/${planId}/actions/${actionId}/apply`, {});
export const dismissOrchestratorAction = (planId: string, actionId: string) =>
  post<OrchestratorAction>(`/orchestrator/plans/${planId}/actions/${actionId}/dismiss`, {});
