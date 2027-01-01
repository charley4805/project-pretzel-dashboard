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
  type: 'support' | 'social' | 'leadgen' | 'orchestrator';
  status: 'online' | 'busy' | 'warning' | 'error' | 'offline' | 'idle';
  description?: string;
  handle?: string;
}

export interface ActivityRecord {
  id: string;
  agentId?: string;
  agentType: 'support' | 'social' | 'leadgen' | 'orchestrator';
  agentName: string;
  action: string;
  detail: string;
  timestamp: string;
  badge?: string;
  badgeColor?: string;
}

export interface EngineStatus {
  on: boolean;
  detail: string | null;
  publisher?: string;
  blockers?: string[];
}

export interface AgentsOverview {
  agents: AgentRecord[];
  summary: { total: number; online: number; busy: number; warning: number; error: number };
  recent_activity: ActivityRecord[];
  runtime: RuntimeStatus;
  kpis: {
    openTickets: number;
    escalatedTickets: number;
    ticketSource: 'gmail' | 'none';
    postsAwaitingApproval: number;
    postsScheduled: number;
    postsPublishedWeek: number;
    activeCampaigns: number;
    openMentions: number;
    leads: number;
    emailsSentToday: number;
    emailDailyCap: number;
    emailsAwaitingApproval: number;
    repliesThisMonth: number;
    replyRate: number | null;
  };
  engines: Record<'socialAutopilot' | 'outreach' | 'orchestrator' | 'engagement' | 'supportInbox', EngineStatus>;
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
  /** Unapproved knowledge (drafts or vault questions) that matches this ticket; not used in the reply. */
  unconfirmedTopics?: { id: string; title: string; source?: 'kb' | 'vault' }[];
  /** Facts the agent needed that the vault doesn't have, phrased as questions for the owner. */
  knowledgeGaps?: string[];
  sentMessage: Record<string, unknown> | null;
  /** The product expert's view of the draft; null when its gate is off. */
  expert?: ExpertVerdict | null;
  /** Asked to send, but the expert did not pass it. */
  held?: boolean;
}

export interface ExpertVerdict {
  passed: boolean;
  verdict: 'aligned' | 'revise' | 'blocked' | 'unverified';
  summary: string;
  issues: string[];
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
  source: 'gmail' | 'none';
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

export interface OutreachConfig {
  enabled: boolean;
  sendMode: 'approval' | 'auto';
  dailyCap: number;
  sendHoursUtc: number[];
  sendDays: number[];
  followUpDays: number[];
  autoDraft: boolean;
  autoScore: boolean;
  fromName: string;
  signature: string;
  postalAddress: string;
  offer: string;
  /** How hard Claude thinks over each email. Higher reads better and costs more. */
  draftEffort?: 'low' | 'medium' | 'high';
  /** Read the lead's public website before the first email (also needs LEAD_RESEARCH on the server). */
  researchLeads?: boolean;
}

export interface LeadgenConfig extends BaseAgentConfig {
  kind: 'leadgen';
  idealCustomerProfile: string;
  scoringWeights: ScoringWeights;
  qualifyThreshold: number;
  outreach?: OutreachConfig;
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
  /** Platforms still over their length limit after the agent's rewrite; never published as-is. */
  overLimit?: string[];
  /** Links taken out of the X variant by "No links on X". */
  xLinksRemoved?: string[];
  /** Quality review: rules always, plus a second Claude call before anything publishes on its own. */
  review?: QualityReview;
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
  /** The opening style the agent was asked to use (chosen by the learning loop on autopilot). */
  hook?: string | null;
  /** What the post did in its first week: site visits (posts with a tracked link) and X engagement. */
  outcome?: {
    visits?: number; signups?: number; final?: boolean; measuredAt?: string;
    /** Why a zero isn't final yet (tracking not proven since the post's week ended). */
    waiting?: string;
    x?: { likes: number; replies: number; reposts: number; quotes: number; impressions?: number | null;
      engagements: number; final: boolean; /** first read long after day 7: shown, not learned from */ late?: boolean };
  };
  /** Knowledge base documents that grounded the post. */
  groundingPaths?: string[];
  factsVersion?: number | null;
}

export interface PublisherStatus {
  provider: 'linkedin' | 'x' | 'direct' | 'postiz' | 'dry-run';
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
  | 'mrr' | 'knot_contractors' | 'knot_active_listings' | 'sales_replies';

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
  maxDailyEmails?: number;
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

export type OrchestratorActionType =
  | 'set_cadence' | 'reorder_topics' | 'add_topics' | 'enable_autopilot' | 'operator_task'
  | 'draft_campaign_posts' | 'enable_outreach' | 'set_outreach_cap';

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
  /** A week after a lever action is applied: the goal metric the week before vs the week after. */
  followUp?: ActionFollowUp;
}

export interface ActionFollowUp {
  metric: string;
  dueAt: string;
  measuredAt?: string;
  before?: number;
  after?: number;
  change?: number | null;
  note?: string;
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
  outreachLever?: boolean;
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
    lastCadenceChangeAt: string | null;
    outreach?: { enabled: boolean; sendMode: 'approval' | 'auto'; dailyCap: number; sentToday: number; sentThisMonth: number;
      repliesThisMonth: number; replyRate: number | null; leads: number; blockers: string[] };
    activeCampaigns?: number; openMentions?: number };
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
// ── Daily check-in: what every agent finished today ─────────

export interface CheckinMetric { label: string; value: number; tone?: 'amber' | 'red' }

export interface CheckinAgentReport {
  agentId: string;
  name: string;
  type: string;
  status: 'worked' | 'idle' | 'blocked';
  done: CheckinMetric[];
  open: CheckinMetric[];
  blockers: string[];
  /** Where to clear the blockers (dashboard path or external URL). Missing on check-ins saved before it existed. */
  fixes?: { label: string; href: string; external?: boolean }[];
  activity: { action: string; detail: string; at: string }[];
}

export interface Checkin {
  id: string;
  createdAt: string;
  date: string;
  timezone: string;
  auto: boolean;
  source: 'claude' | 'template';
  llmError: string | null;
  summary: { headline: string; wins: string[]; gaps: string[]; nextMoves: { agentId: string; move: string }[] };
  pace: { status: PaceStatus; percentComplete: number; progress: number | null; goalAmount: number | null } | null;
  agents: CheckinAgentReport[];
}

export interface CheckinOverview {
  latest: Checkin | null;
  history: { id: string; date: string; createdAt: string; auto: boolean; headline: string }[];
  timezone: string;
  autoHour: number;
  auto: boolean;
}

export const fetchCheckins = () => request<CheckinOverview>('/orchestrator/checkin');
export const fetchCheckin = (id: string) => request<Checkin>(`/orchestrator/checkin/${encodeURIComponent(id)}`);
export const runCheckin = (timezone: string) => post<Checkin>('/orchestrator/checkin', { timezone });
export const applyOrchestratorAction = (planId: string, actionId: string) =>
  post<OrchestratorAction>(`/orchestrator/plans/${planId}/actions/${actionId}/apply`, {});
export const dismissOrchestratorAction = (planId: string, actionId: string) =>
  post<OrchestratorAction>(`/orchestrator/plans/${planId}/actions/${actionId}/dismiss`, {});


// ── Connections (Settings → Connections) ────────────────────

export type ConnectionStatus = 'connected' | 'partial' | 'error' | 'missing';

export interface Connection {
  id: string;
  name: string;
  category: 'ai' | 'email' | 'social' | 'data';
  status: ConnectionStatus;
  detail: string;
  unlocks: string[];
  env: { name: string; set: boolean }[];
  setup: string[];
  docs: string;
  publishing?: boolean;
  tokenExpiresAt?: string | null;
  account?: string | null;
  canSend?: boolean | null;
  oauth?: XOAuthStatus;
}

/** X account connected through OAuth 2.0 (Settings → Connections → Connect X account). Never holds tokens. */
export interface XOAuthStatus {
  configured: boolean;
  connected: boolean;
  username: string | null;
  connectedAt: string | null;
  scope: string | null;
  callbackUrl: string | null;
  persistent: boolean;
  lastError: string | null;
}

export interface ConnectionsSummary {
  connections: Connection[];
  counts: Partial<Record<ConnectionStatus, number>>;
  publisher: PublisherStatus & { choice: string | null };
}

export const fetchConnections = () => request<ConnectionsSummary>('/integrations');
/** Settings → Social Agent → Publishing channels: where approved posts actually go. */
export interface PublishingChannel {
  id: 'twitter' | 'linkedin' | 'instagram' | 'facebook';
  name: string;
  managedBy: 'dashboard' | 'postiz';
  enabled: boolean;
  live: boolean;
  ready: boolean;
  account: string | null;
  reason: string | null;
}

export interface PublishingChannels {
  channels: PublishingChannel[];
  source: 'dashboard' | 'env';
  xNoLinks: boolean;
  envValue: string | null;
  provider: string;
  ok: boolean;
  reason: string | null;
}

export const fetchPublishingChannels = () => request<PublishingChannels>('/social/publishing-channels');
/** enabled: direct channels to publish to ([] = dry run); null hands control back to SOCIAL_PUBLISHER. */
export const savePublishingChannels = (enabled: string[] | null) =>
  request<PublishingChannels>('/social/publishing-channels', { method: 'PUT', body: JSON.stringify({ enabled }) });
export const saveXNoLinks = (noLinks: boolean) =>
  request<PublishingChannels>('/social/publishing-channels/x-links', { method: 'PUT', body: JSON.stringify({ noLinks }) });
export const fetchXOAuthStatus = () => request<XOAuthStatus>('/x/oauth/status');
export const startXOAuth = () => post<{ url: string; callbackUrl: string | null }>('/x/oauth/start', {});
export const disconnectXOAuth = () => post<XOAuthStatus>('/x/oauth/disconnect', {});

// ── Campaigns ───────────────────────────────────────────────

export type CampaignStatus = 'draft' | 'active' | 'paused' | 'completed';

export interface CampaignInput {
  name: string;
  description: string;
  goal: string;
  audience: string;
  status: CampaignStatus;
  platforms: string[];
  startDate: string | null;
  endDate: string | null;
  angles: string[];
  landingUrl: string;
  postsPerWeek: number;
}

export interface CampaignRecord extends CampaignInput {
  id: string;
  createdAt: string;
  posts: number;
  published: number;
  scheduled: number;
  awaitingApproval: number;
  failed: number;
  visits: number | null;
  signups: number | null;
}

export const fetchCampaigns = () => request<CampaignRecord[]>('/social/campaigns');
export const createCampaign = (body: CampaignInput) => post<CampaignRecord>('/social/campaigns', body);
export const updateCampaign = (id: string, body: Partial<CampaignInput>) =>
  request<CampaignRecord>(`/social/campaigns/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(body) });
export const deleteCampaign = (id: string) =>
  request<{ deleted: string }>(`/social/campaigns/${encodeURIComponent(id)}`, { method: 'DELETE' });
export const generateCampaignPosts = (id: string, count = 3) =>
  post<{ posts: SocialPostRecord[]; campaign: CampaignRecord }>(`/social/campaigns/${encodeURIComponent(id)}/generate`, { count });

// ── Engagement (X mentions, LinkedIn comments) ─────────────────────────────────

export interface EngagementItem {
  id: string;
  externalId: string;
  platform: 'twitter' | 'linkedin';
  actionType: 'mention' | 'comment';
  userName: string;
  userHandle: string;
  content: string;
  createdAt: string | null;
  url: string;
  likes: number;
  replies: number;
  /** skipped: Claude judged it spam, so it left the queue without a reply. */
  status: 'new' | 'drafted' | 'skipped' | 'replied' | 'dismissed';
  draft: string | null;
  intent?: string;
  worthReplying?: boolean;
  flaggedWords?: string[];
  draftSource?: 'claude' | 'template';
  expert?: ExpertVerdict | null;
  reply: { text: string; url: string; by: string; at: string } | null;
  error?: string | null;
}

export interface EngagementStatus {
  configured: boolean;
  connected: boolean;
  username: string | null;
  lastSyncAt: string | null;
  lastError: string | null;
  canReply: boolean;
  linkedin?: { configured: boolean; lastSyncAt: string | null; lastError: string | null };
  total: number;
  open: number;
  replied: number;
  skipped?: number;
}

export const fetchEngagement = () => request<{ items: EngagementItem[]; status: EngagementStatus }>('/social/engagement');
export const syncEngagement = () => post<{ items: EngagementItem[]; status: EngagementStatus }>('/social/engagement/sync', {});
export const draftEngagementReply = (id: string, instructions?: string) =>
  post<EngagementItem>(`/social/engagement/${encodeURIComponent(id)}/draft`, { instructions: instructions || null });
export const sendEngagementReply = (id: string, text: string) =>
  post<EngagementItem>(`/social/engagement/${encodeURIComponent(id)}/reply`, { text });
export const dismissEngagement = (id: string) =>
  post<EngagementItem>(`/social/engagement/${encodeURIComponent(id)}/dismiss`, {});

// ── Sales outreach (cold email) ─────────────────────────────

export type LeadStage = 'discovered' | 'qualified' | 'contacted' | 'responded' | 'meeting_scheduled' | 'converted' | 'lost';

export interface LeadRecord {
  id: string;
  name: string;
  email?: string;
  company?: string;
  role?: string;
  website?: string;
  location?: string;
  industry?: string;
  source?: string;
  painPoint?: string;
  notes?: string;
  tags?: string[];
  score: number | null;
  stage: LeadStage;
  createdAt?: string;
  lastContactedAt?: string | null;
  repliedAt?: string | null;
  lastReply?: string;
  unsubscribed?: boolean;
  sequence?: { touch: number; nextAt: string | null; threadId: string | null; stoppedReason?: string };
  research?: LeadResearch;
}

export type LeadResearchStatus =
  | 'ok' | 'existing_user' | 'free_mail' | 'no_domain' | 'blocked' | 'robots' | 'unreachable' | 'empty' | 'error';

/** What the agent read on the lead's public website. Only facts quoted word-for-word from a page are kept. */
export interface LeadResearch {
  status: LeadResearchStatus;
  at: string;
  host?: string | null;
  url?: string | null;
  summary?: string;
  facts?: { fact: string; quote: string; url: string }[];
  services?: string[];
  serviceArea?: string;
  dropped?: number;
  error?: string | null;
  /** A later "Research again" failed; the verified result above was kept. */
  refreshError?: string;
  refreshedAt?: string;
}

export type OutreachStatus = 'draft' | 'approved' | 'sending' | 'sent' | 'failed' | 'cancelled';

export interface OutreachMessage {
  id: string;
  leadId: string;
  to: string;
  toName?: string;
  touch: number;
  subject: string;
  body: string;
  status: OutreachStatus;
  source: 'claude' | 'template';
  createdAt: string;
  approvedBy?: string;
  sentAt?: string;
  error?: string | null;
  /** Gmail never confirmed or denied the send; held until it is reconciled against Sent. */
  outcomeUnknown?: boolean;
  review?: QualityReview;
  humanDecision?: HumanDecision;
  /** The first email was written with website research in hand. */
  researched?: boolean;
  /** The opening the learning loop chose for this lead's first email. */
  angle?: 'problem' | 'question' | 'outcome' | null;
  factsVersion?: number | null;
}

export interface QualityReview {
  passed: boolean;
  issues: string[];
  ruleIssues: string[];
  critic: { passed: boolean; score: number; unsupportedClaims: string[]; issues: string[] } | null;
  criticError?: string | null;
  at: string;
}

export interface HumanDecision {
  outcome: 'approved_unchanged' | 'approved_edited' | 'rejected';
  editRatio?: number;
  by: string;
  at: string;
}

export interface SendingBreaker {
  trippedAt: string;
  reason: string;
  by: string;
  metrics: Record<string, unknown> | null;
}

export interface MailboxHealth {
  windowDays: number;
  sent: number;
  bounces: number;
  optOuts: number;
  replies: number;
  bounceRate: number | null;
  optOutRate: number | null;
  replyRate: number | null;
  status: 'ok' | 'warning' | 'insufficient_data' | 'tripped';
  breaker: SendingBreaker | null;
  thresholds: { maxBounceRate: number; maxOptOutRate: number; minSends: number; maxBouncesSmallSample: number };
}

export interface SalesStatus {
  enabled: boolean;
  sendMode: 'approval' | 'auto';
  dailyCap: number;
  sentToday: number;
  sentThisMonth: number;
  repliesThisMonth: number;
  replyRate: number | null;
  messages: Partial<Record<OutreachStatus, number>>;
  stages: Partial<Record<LeadStage, number>>;
  leads: number;
  suppressed: number;
  blockers: string[];
  inSendWindow: boolean;
  unsubscribeBase: string | null;
  gmail: { configured: boolean; account: string | null; canSend: boolean | null };
  lastRunAt: string | null;
  lastResult: Record<string, unknown> | null;
  loop: boolean;
  declinedThisMonth?: number;
  sendsOutcomeUnknown?: number;
  heldByReview?: number;
  health?: MailboxHealth;
}

export interface ImportResult {
  added: number;
  updated: number;
  skippedCount: number;
  skipped: { row: string; reason: string }[];
}

export const fetchLeads = () => request<LeadRecord[]>('/leads/pipeline');
export const importLeads = (body: { source: string; csv?: string; leads?: Record<string, unknown>[]; tags?: string[] }) =>
  post<ImportResult>('/leads/import', body);
export const importPretzelUsers = (limit = 200) => post<ImportResult>('/leads/import/pretzel-users', { limit });
export const deleteLead = (id: string) =>
  request<{ deleted: string }>(`/leads/${encodeURIComponent(id)}`, { method: 'DELETE' });
export const fetchSalesStatus = () => request<SalesStatus>('/sales/status');
export const runSales = () => post<Record<string, unknown>>('/sales/run?force=true', {});
export const fetchSalesMessages = (status?: OutreachStatus) =>
  request<OutreachMessage[]>(`/sales/messages${status ? `?status=${status}` : ''}`);
export const draftSalesEmail = (leadId: string, instructions?: string) =>
  post<OutreachMessage>(`/sales/leads/${encodeURIComponent(leadId)}/draft`, { instructions: instructions || null });
export const approveSalesEmail = (id: string, body: { subject?: string; body?: string; sendNow?: boolean }) =>
  post<OutreachMessage>(`/sales/messages/${encodeURIComponent(id)}/approve`, body);
export const rejectSalesEmail = (id: string) => post<OutreachMessage>(`/sales/messages/${encodeURIComponent(id)}/reject`, {});
export const fetchSalesHealth = () => request<MailboxHealth>('/sales/health');
export const resetSalesBreaker = () => post<MailboxHealth>('/sales/breaker/reset', {});
export const researchLead = (leadId: string) =>
  post<LeadResearch>(`/sales/leads/${encodeURIComponent(leadId)}/research`, {});

// ── Company facts (what every agent may say about us) ───────

export interface CompanyFactSheet {
  overview: string;
  facts: string[];
  pricing: string;
  proofPoints: string[];
  bannedClaims: string[];
}

export interface CompanyFacts extends CompanyFactSheet {
  version: number;
  updatedAt: string | null;
  updatedBy: string | null;
  defaultOverview: string;
  isSet: boolean;
  persistent: boolean;
}

export const fetchCompanyFacts = () => request<CompanyFacts>('/facts');
export const saveCompanyFacts = (patch: Partial<CompanyFactSheet>) =>
  request<CompanyFacts>('/facts', { method: 'PUT', body: JSON.stringify(patch) });
export const suppressEmail = (email: string) => post<{ suppressed: string }>('/sales/suppress', { email });

// ── Autonomy: readiness per channel, kill switch, alerts ───────────────────

export type AutonomyChannel = 'social' | 'outreach_first' | 'outreach_followup' | 'engagement';

export interface ChannelReadiness {
  decisions: number;
  approvedUnchanged: number;
  approvedEdited: number;
  rejected: number;
  unchangedRate: number | null;
  rejectedRate: number | null;
  avgEditRatio: number | null;
  gateAgreement: { judged: number; rate: number | null };
  mode: string;
  ready: boolean;
  recommendation: string;
}

export interface AutonomyReadiness {
  policy: { windowDays: number; minDecisions: number; minUnchanged: number; maxRejected: number };
  channels: Record<AutonomyChannel, ChannelReadiness>;
}

export interface KillSwitchResult {
  by: string;
  at: string;
  modes?: string;
  emailsReturnedToDraft?: number;
  postsUnscheduled?: number;
  errors: string[];
}

export interface AlertEntry {
  id: string;
  key: string;
  title: string;
  detail: string;
  severity: 'info' | 'warning' | 'critical' | string;
  at: string;
  delivered: string[];
  errors: string[];
}

export interface AlertsOverview {
  channels: string[];
  recent: AlertEntry[];
  open: { key: string; title: string; detail: string; severity: string }[];
}

export const fetchAutonomyReadiness = () => request<AutonomyReadiness>('/autonomy/readiness');
export const pressKillSwitch = () => post<KillSwitchResult>('/autonomy/kill-switch', {});
export const fetchAlerts = () => request<AlertsOverview>('/alerts');
export const testAlert = () => post<AlertEntry>('/alerts/test', {});


// ── Learning (what works) ───────────────────────────────────

export type LearningExperimentName = 'social_hook' | 'social_topic' | 'email_angle';
export type LearningObjective = 'visits' | 'engagement' | 'positive_reply';

export interface LearningArm {
  arm: string;
  label: string;
  /** Results that count (finished window, measurable). */
  n: number;
  total: number;
  /** Tried, no result yet (inside the window, or a post with no link under the visits objective). */
  pending: number;
  tries: number;
  harms: number;
  observedMean: number | null;
  posteriorMean: number;
  /** 90% credible interval for the true average. */
  low: number | null;
  high: number | null;
  /** Chance this option is the best one, given the data so far. */
  pBest: number;
  suspended?: { at?: string; reason?: string } | null;
}

export interface LearningExperiment {
  name: LearningExperimentName;
  label: string;
  unit: string;
  kind: 'count' | 'rate';
  objective: LearningObjective;
  objectiveLabel: string;
  objectives: LearningObjective[];
  paused: boolean;
  pinned: string | null;
  status: 'off' | 'paused' | 'pinned' | 'no_signal' | 'exploring' | 'leaning' | 'winner';
  leader: string | null;
  note: string;
  arms: LearningArm[];
}

export interface LearningReport {
  enabled: boolean;
  experiments: LearningExperiment[];
  decisions: { at: string; experiment: LearningExperimentName; arm: string; mode: 'warmup' | 'explore' | 'thompson' | 'pinned' }[];
  lastRefreshAt: string | null;
  lastRefresh: { visitsUpdated?: number; xUpdated?: number; errors?: string[]; suspended?: string[];
    unproven?: number } | null;
  trackingGap: string | null;
  explore: number;
  warmup: number;
  persistent: boolean;
}

export const fetchLearning = () => request<LearningReport>('/learning');
export const refreshLearning = () => post<LearningReport>('/learning/refresh', {});
export const updateLearning = (
  name: LearningExperimentName,
  patch: { paused?: boolean; pinned?: string | null; objective?: LearningObjective; reinstate?: string },
) => request<LearningReport>(`/learning/${name}`, { method: 'PUT', body: JSON.stringify(patch) });
