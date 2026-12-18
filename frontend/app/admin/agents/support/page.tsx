'use client';

import { useState, useRef, useEffect, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Search,
  Send,
  Paperclip,
  AlertTriangle,
  MessageSquare,
  MoreVertical,
  Check,
  ChevronDown,
  UserCheck,
  ArrowUpCircle,
  CheckCircle2,
  Clock,
  Sparkles,
  Loader2,
  ArrowLeft,
  Mail,
  RefreshCw,
  Inbox,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import {
  fetchSupportConversations,
  fetchSupportSource,
  syncSupportInbox,
  setConversationStatus,
  requestSupportReply,
  sendSupportMessage,
  escalateConversation,
  createVaultArticle,
  mergeById,
  defined,
  type SupportReplyResult,
  type SupportSource,
} from '@/lib/api';
import { usePolling } from '@/lib/use-polling';
import { SampleDataNotice, hasSampleRecords } from '@/components/agents/sample-data-notice';
import { RuntimeBadge, SourceTag } from '@/components/agents/runtime-badge';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { ScrollArea } from '@/components/ui/scroll-area';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  DropdownMenuSeparator,
} from '@/components/ui/dropdown-menu';

// --- Types -------------------------------------------------------------------

type ConversationStatus = 'active' | 'resolved' | 'escalated' | 'waiting';
type Priority = 'low' | 'medium' | 'high' | 'critical';
type Sentiment = 'positive' | 'neutral' | 'negative' | 'very_negative';
type AgentWorkStatus = 'online' | 'busy' | 'offline';
type Severity = 'critical' | 'high' | 'medium';

interface ChatMessage {
  id: string;
  type: 'customer' | 'agent' | 'system';
  content: string;
  timestamp: string;
  agentName?: string;
  avatar?: string;
  cannedLabel?: string;
}

interface Conversation {
  id: string;
  userName: string;
  email: string;
  avatar: string;
  plan: string;
  lastMessage: string;
  timestamp: string;
  status: ConversationStatus;
  priority: Priority;
  sentiment: Sentiment;
  unread: number;
  ticketNumber: string;
  tags: string[];
  messages: ChatMessage[];
  subject?: string;
}

interface SupportAgent {
  id: string;
  number: string;
  name: string;
  avatar: string;
  status: AgentWorkStatus;
  currentTask: string;
  load: number;
  conversations: number;
  totalToday: number;
  avgResponseTime: string;
  uptime: string;
}

interface EscalationTicket {
  id: string;
  ticketNumber: string;
  customer: string;
  plan: string;
  issue: string;
  reason: string;
  waitingTime: string;
  solutionsTried: string[];
  severity: Severity;
  assignedTeam: string;
}

// --- Mock Data ---------------------------------------------------------------

const planColors: Record<string, string> = {
  Enterprise: 'bg-violet-500/15 text-violet-400',
  Pro: 'bg-sky-500/15 text-sky-400',
  Starter: 'bg-slate-800/50 text-slate-400',
};

const statusConfig: Record<ConversationStatus, { color: string; bg: string; dot: string; label: string }> = {
  active: { color: 'text-emerald-400', bg: 'bg-emerald-500/10', dot: 'bg-emerald-500/100', label: 'Active' },
  resolved: { color: 'text-slate-400', bg: 'bg-slate-800/50', dot: 'bg-slate-400', label: 'Resolved' },
  escalated: { color: 'text-red-400', bg: 'bg-red-500/10', dot: 'bg-red-500/100', label: 'Escalated' },
  waiting: { color: 'text-amber-400', bg: 'bg-amber-500/10', dot: 'bg-amber-500/100', label: 'Waiting' },
};

const priorityConfig: Record<Priority, { color: string; bg: string; label: string }> = {
  low: { color: 'text-slate-400', bg: 'bg-slate-800/50', label: 'Low' },
  medium: { color: 'text-sky-400', bg: 'bg-sky-500/15', label: 'Medium' },
  high: { color: 'text-amber-400', bg: 'bg-amber-500/15', label: 'High' },
  critical: { color: 'text-red-400', bg: 'bg-red-500/15', label: 'Critical' },
};

const severityConfig: Record<Severity, { color: string; bg: string; border: string; dot: string; label: string }> = {
  critical: { color: 'text-red-400', bg: 'bg-red-500/10', border: 'border-red-500/30', dot: 'bg-red-500/100', label: 'Critical' },
  high: { color: 'text-amber-400', bg: 'bg-amber-500/10', border: 'border-amber-500/30', dot: 'bg-amber-500/100', label: 'High' },
  medium: { color: 'text-sky-400', bg: 'bg-sky-500/10', border: 'border-sky-500/30', dot: 'bg-sky-500/100', label: 'Medium' },
};

// Note: sentiment is part of Conversation type for future use
// Sentiment type available for future enhancements
void 0 as unknown as Record<Sentiment, never>;

const sarahMessages: ChatMessage[] = [
  { id: 'm1', type: 'system', content: 'Conversation started - Enterprise customer\nTicket #4821 created', timestamp: '10:15 AM' },
  { id: 'm2', type: 'agent', content: 'Hello Sarah! Welcome back. I\'m Agent #3. How can I help you today?', timestamp: '10:15 AM', agentName: 'Agent #3', avatar: '/avatar-3\.svg' },
  { id: 'm3', type: 'customer', content: 'Hi, our team has been getting 500 Internal Server Errors on the API for the past hour. This is blocking our checkout flow. Very urgent.', timestamp: '10:16 AM', avatar: '/avatar-6\.svg' },
  { id: 'm4', type: 'agent', content: "I'm sorry to hear that. Let me check your account status and recent API logs right away.", timestamp: '10:17 AM', agentName: 'Agent #3', avatar: '/avatar-3\.svg' },
  { id: 'm5', type: 'system', content: 'Agent #3 is checking server logs...', timestamp: '10:18 AM' },
  { id: 'm6', type: 'agent', content: 'I can see the issue. There was a rate limiting misconfiguration on your Enterprise plan. I\'m fixing it now.', timestamp: '10:19 AM', agentName: 'Agent #3', avatar: '/avatar-3\.svg', cannedLabel: 'Rate Limit Fix' },
  { id: 'm7', type: 'customer', content: "Okay, how long will it take? Our customers can't complete purchases.", timestamp: '10:20 AM', avatar: '/avatar-6\.svg' },
  { id: 'm8', type: 'agent', content: "The fix is deploying now. It should be resolved within 2-3 minutes. I'll monitor it and confirm once it's live.", timestamp: '10:21 AM', agentName: 'Agent #3', avatar: '/avatar-3\.svg' },
  { id: 'm9', type: 'system', content: 'Fix deployed at 10:23 AM - Monitoring...', timestamp: '10:23 AM' },
  { id: 'm10', type: 'agent', content: 'Great news! The fix is live. I\'ve verified that your API endpoints are responding with 200 OK. Can you try a test transaction?', timestamp: '10:25 AM', agentName: 'Agent #3', avatar: '/avatar-3\.svg' },
  { id: 'm11', type: 'customer', content: 'Let me check with our dev team...', timestamp: '10:28 AM', avatar: '/avatar-6\.svg' },
  { id: 'm12', type: 'customer', content: "Yes! It's working now. Thank you so much for the quick resolution.", timestamp: '10:32 AM', avatar: '/avatar-6\.svg' },
  { id: 'm13', type: 'agent', content: "You're very welcome, Sarah. I've also increased your rate limit buffer by 20% as a precaution. Is there anything else I can help with?", timestamp: '10:33 AM', agentName: 'Agent #3', avatar: '/avatar-3\.svg' },
];

const defaultConversations: Conversation[] = [
  { id: '1', userName: 'Sarah Mitchell', email: 'sarah@acme.com', avatar: '/avatar-6\.svg', plan: 'Enterprise', lastMessage: 'The API keeps returning 500 errors...', timestamp: '2m', status: 'active', priority: 'critical', sentiment: 'negative', unread: 2, ticketNumber: '#4821', tags: ['Enterprise', 'Technical'], messages: sarahMessages },
  { id: '2', userName: 'Mike Rodriguez', email: 'mike@techcorp.io', avatar: '/avatar-2\.svg', plan: 'Pro', lastMessage: 'Can I get a refund for last month?', timestamp: '4m', status: 'active', priority: 'medium', sentiment: 'neutral', unread: 1, ticketNumber: '#4822', tags: ['Billing'], messages: [] },
  { id: '3', userName: 'Jessica Taylor', email: 'jessica@startup.co', avatar: '/avatar-4\.svg', plan: 'Starter', lastMessage: 'How do I connect Zapier?', timestamp: '6m', status: 'waiting', priority: 'low', sentiment: 'neutral', unread: 0, ticketNumber: '#4824', tags: ['Integration'], messages: [] },
  { id: '4', userName: 'David Kim', email: 'david@enterprise.com', avatar: '/avatar-5\.svg', plan: 'Enterprise', lastMessage: 'Urgent: Our team lost dashboard access', timestamp: '8m', status: 'escalated', priority: 'critical', sentiment: 'very_negative', unread: 3, ticketNumber: '#4823', tags: ['Enterprise', 'Urgent'], messages: [] },
  { id: '5', userName: 'Emily Chen', email: 'emily@design.studio', avatar: '/avatar-1\.svg', plan: 'Pro', lastMessage: 'Feature request: dark mode for mobile', timestamp: '12m', status: 'waiting', priority: 'low', sentiment: 'positive', unread: 0, ticketNumber: '#4825', tags: ['Feature'], messages: [] },
  { id: '6', userName: 'James Wilson', email: 'james@smallbiz.com', avatar: '/avatar-3\.svg', plan: 'Starter', lastMessage: 'Billing cycle question', timestamp: '15m', status: 'active', priority: 'medium', sentiment: 'neutral', unread: 0, ticketNumber: '#4826', tags: ['Billing'], messages: [] },
  { id: '7', userName: 'Anna Lopez', email: 'anna@saas.co', avatar: '/avatar-4\.svg', plan: 'Pro', lastMessage: 'Webhook not firing on payment success', timestamp: '18m', status: 'active', priority: 'high', sentiment: 'negative', unread: 1, ticketNumber: '#4827', tags: ['Technical'], messages: [] },
  { id: '8', userName: 'Robert Brown', email: 'robert@bigco.org', avatar: '/avatar-2\.svg', plan: 'Enterprise', lastMessage: 'Need help with SSO configuration', timestamp: '22m', status: 'waiting', priority: 'high', sentiment: 'neutral', unread: 0, ticketNumber: '#4828', tags: ['Enterprise', 'Security'], messages: [] },
  { id: '9', userName: 'Lisa Wang', email: 'lisa@freelance.net', avatar: '/avatar-1\.svg', plan: 'Starter', lastMessage: 'Export data to CSV?', timestamp: '25m', status: 'resolved', priority: 'low', sentiment: 'positive', unread: 0, ticketNumber: '#4829', tags: ['Data'], messages: [] },
  { id: '10', userName: 'Tom Martinez', email: 'tom@mobile.app', avatar: '/avatar-5\.svg', plan: 'Pro', lastMessage: 'Integration with Salesforce', timestamp: '28m', status: 'active', priority: 'medium', sentiment: 'neutral', unread: 0, ticketNumber: '#4830', tags: ['Integration'], messages: [] },
  { id: '11', userName: 'Karen Lee', email: 'karen@consulting.com', avatar: '/avatar-6\.svg', plan: 'Enterprise', lastMessage: 'Custom reporting permissions', timestamp: '32m', status: 'escalated', priority: 'high', sentiment: 'negative', unread: 2, ticketNumber: '#4831', tags: ['Enterprise', 'Feature'], messages: [] },
  { id: '12', userName: 'Chris Evans', email: 'chris@ecommerce.io', avatar: '/avatar-3\.svg', plan: 'Starter', lastMessage: 'Password reset not working', timestamp: '35m', status: 'waiting', priority: 'medium', sentiment: 'neutral', unread: 0, ticketNumber: '#4832', tags: ['Account'], messages: [] },
  { id: '13', userName: 'Amanda White', email: 'amanda@techcorp.io', avatar: '/avatar-4\.svg', plan: 'Pro', lastMessage: 'API rate limit increase request', timestamp: '40m', status: 'active', priority: 'medium', sentiment: 'neutral', unread: 0, ticketNumber: '#4833', tags: ['Technical'], messages: [] },
  { id: '14', userName: 'Daniel Park', email: 'daniel@bigco.org', avatar: '/avatar-2\.svg', plan: 'Enterprise', lastMessage: 'Data migration from competitor', timestamp: '45m', status: 'active', priority: 'high', sentiment: 'positive', unread: 1, ticketNumber: '#4834', tags: ['Enterprise', 'Migration'], messages: [] },
  { id: '15', userName: 'Rachel Green', email: 'rachel@startup.co', avatar: '/avatar-1\.svg', plan: 'Starter', lastMessage: 'Cancel my subscription', timestamp: '50m', status: 'waiting', priority: 'medium', sentiment: 'negative', unread: 0, ticketNumber: '#4835', tags: ['Billing'], messages: [] },
];

const supportAgents: SupportAgent[] = [
  { id: 'a1', number: 'Agent #1', name: 'Nexus-1', avatar: '/avatar-1\.svg', status: 'online', currentTask: 'Handling #4821 - API issue', load: 65, conversations: 4, totalToday: 28, avgResponseTime: '1m 42s', uptime: '4h 12m' },
  { id: 'a2', number: 'Agent #2', name: 'Nexus-2', avatar: '/avatar-2\.svg', status: 'online', currentTask: 'Resolving billing dispute', load: 80, conversations: 5, totalToday: 34, avgResponseTime: '2m 15s', uptime: '5h 30m' },
  { id: 'a3', number: 'Agent #3', name: 'Nexus-3', avatar: '/avatar-3\.svg', status: 'online', currentTask: 'New chat - Enterprise', load: 45, conversations: 3, totalToday: 19, avgResponseTime: '1m 28s', uptime: '3h 45m' },
  { id: 'a4', number: 'Agent #4', name: 'Nexus-4', avatar: '/avatar-4\.svg', status: 'busy', currentTask: '3 escalations queued', load: 90, conversations: 6, totalToday: 41, avgResponseTime: '3m 05s', uptime: '6h 10m' },
  { id: 'a5', number: 'Agent #5', name: 'Nexus-5', avatar: '/avatar-5\.svg', status: 'online', currentTask: 'Password reset x2', load: 55, conversations: 3, totalToday: 22, avgResponseTime: '1m 55s', uptime: '4h 50m' },
  { id: 'a6', number: 'Agent #6', name: 'Nexus-6', avatar: '/avatar-6\.svg', status: 'offline', currentTask: 'Scheduled maintenance', load: 0, conversations: 0, totalToday: 0, avgResponseTime: '-', uptime: '0m' },
];

const escalationTickets: EscalationTicket[] = [
  { id: 'e1', ticketNumber: '#4823', customer: 'David Kim', plan: 'Enterprise', issue: 'Database connection timeout - checkout blocked', reason: 'Infrastructure failure affecting multiple customers', waitingTime: '8m', solutionsTried: ['Restarted DB connection pool', 'Checked network latency', 'Verified DNS resolution'], severity: 'critical', assignedTeam: 'Infrastructure' },
  { id: 'e2', ticketNumber: '#4819', customer: 'Karen Lee', plan: 'Enterprise', issue: 'SSO misconfig - 200 users locked out', reason: 'IdP certificate expired, needs manual rotation', waitingTime: '22m', solutionsTried: ['Verified SAML config', 'Re-exported metadata', 'Tested with staging IdP'], severity: 'high', assignedTeam: 'Security' },
  { id: 'e3', ticketNumber: '#4817', customer: 'Tom Chen', plan: 'Pro', issue: 'Webhook delivery failure - payment notifications', reason: 'Retry queue backed up > 10K events', waitingTime: '35m', solutionsTried: ['Cleared dead letter queue', 'Increased retry count', 'Verified endpoint health'], severity: 'high', assignedTeam: 'Platform' },
  { id: 'e4', ticketNumber: '#4812', customer: 'Lisa Park', plan: 'Pro', issue: 'Custom field API returning null values', reason: 'Schema migration incomplete for custom fields', waitingTime: '1h 12m', solutionsTried: ['Re-ran migration script', 'Checked field mappings', 'Verified API version'], severity: 'medium', assignedTeam: 'API Team' },
];

const cannedResponses = [
  { category: 'Greetings', items: [
    { label: 'Welcome greeting', text: 'Hello! Thanks for contacting Project Pretzel support. How can I help you today?' },
    { label: 'Welcome back', text: 'Welcome back! Great to see you again. What can I assist with?' },
  ]},
  { category: 'Technical', items: [
    { label: 'Password reset steps', text: 'I can help you reset your password. Please check your email for a reset link which will arrive within 2 minutes.' },
    { label: 'Clear cache', text: 'Please try clearing your browser cache and cookies, then refresh the page. This resolves most display issues.' },
  ]},
  { category: 'Billing', items: [
    { label: 'Refund processed', text: 'Your refund has been processed and should appear in your account within 3-5 business days.' },
    { label: 'Plan upgrade', text: 'I can help you upgrade your plan. The new features will be available immediately after payment confirmation.' },
  ]},
  { category: 'Closing', items: [
    { label: 'Anything else?', text: "Is there anything else I can help you with today? I'm here to assist!" },
    { label: 'Thank you', text: 'Thank you for reaching out! If you need anything else, feel free to ask. Have a great day!' },
  ]},
];

const filterTabs = [
  { key: 'all', label: 'All' },
  { key: 'active', label: 'Active' },
  { key: 'waiting', label: 'Waiting' },
  { key: 'resolved', label: 'Resolved' },
  { key: 'escalated', label: 'Escalated' },
] as const;

/** Email tickets come from Gmail (ids "gm-<threadId>"); replies to them are real emails. */
const isEmailTicket = (id: string) => id.startsWith('gm-');

/** Stable stock avatar per conversation id (the API has no customer photos). */
function avatarFor(id: string): string {
  let h = 0;
  for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) | 0;
  return `/avatar-${(Math.abs(h) % 6) + 1}.svg`;
}

function syncedAgo(iso: string | null): string {
  if (!iso) return 'never';
  const secs = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (secs < 60) return 'just now';
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  return `${Math.floor(secs / 3600)}h ago`;
}

// --- Animation Config --------------------------------------------------------

const listItemStagger = {
  hidden: { opacity: 0, x: -12 },
  visible: (i: number) => ({
    opacity: 1,
    x: 0,
    transition: { delay: i * 0.025, duration: 0.3, ease: 'easeOut' as const },
  }),
};

const messageStagger = {
  hidden: { opacity: 0, y: 8 },
  visible: (i: number) => ({
    opacity: 1,
    y: 0,
    transition: { delay: i * 0.03, duration: 0.25, ease: 'easeOut' as const },
  }),
};

const rightPanelStagger = {
  hidden: { opacity: 0, x: 8 },
  visible: (i: number) => ({
    opacity: 1,
    x: 0,
    transition: { delay: i * 0.04, duration: 0.3, ease: 'easeOut' as const },
  }),
};

// --- Typing Indicator --------------------------------------------------------

function TypingIndicator() {
  return (
    <div className="flex items-center gap-1.5 px-4 py-3 bg-slate-900/40 border border-slate-800 rounded-2xl rounded-tl-sm w-fit">
      <div className="w-1.5 h-1.5 bg-slate-400 rounded-full animate-bounce" style={{ animationDelay: '0ms' }} />
      <div className="w-1.5 h-1.5 bg-slate-400 rounded-full animate-bounce" style={{ animationDelay: '150ms' }} />
      <div className="w-1.5 h-1.5 bg-slate-400 rounded-full animate-bounce" style={{ animationDelay: '300ms' }} />
    </div>
  );
}

// --- Status Dot --------------------------------------------------------------

function getStatusDotColor(status: ConversationStatus): string {
  switch (status) {
    case 'active': return '#3FB0BB';
    case 'escalated': return '#FC814A';
    case 'waiting': return '#FFC857';
    case 'resolved': return '#ABA295';
  }
}

// --- Backend normalization ---------------------------------------------------

const AGENT_AVATAR = '/avatar-3.svg';

function normalizeMessages(raw: unknown, customerAvatar: string): ChatMessage[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((m): m is Record<string, unknown> => !!m && typeof m === 'object' && typeof (m as { content?: unknown }).content === 'string')
    .map((m, i) => {
      const type = (['customer', 'agent', 'system'] as const).find((t) => t === m.type) ?? 'customer';
      return {
        id: typeof m.id === 'string' ? m.id : `srv-${i}`,
        type,
        content: m.content as string,
        timestamp: typeof m.timestamp === 'string' ? m.timestamp : '',
        agentName: typeof m.agentName === 'string' ? m.agentName : undefined,
        avatar: typeof m.avatar === 'string' ? m.avatar : type === 'agent' ? AGENT_AVATAR : customerAvatar,
      };
    });
}

function normalizeConversation(raw: Record<string, unknown>, base?: Conversation): Conversation {
  const id = String(raw.id);
  const fallback: Conversation = {
    id, userName: 'Unknown customer', email: '', avatar: avatarFor(id), plan: 'Unknown',
    lastMessage: '', timestamp: '', status: 'active', priority: 'medium', sentiment: 'neutral',
    unread: 0, ticketNumber: '', tags: [], messages: [],
  };
  const start = base ?? fallback;
  const { messages: rawMessages, tags, ...rest } = raw;
  const merged = { ...start, ...defined(rest) } as Conversation;
  merged.tags = Array.isArray(tags) ? (tags as string[]) : start.tags;
  // The server may know fewer messages than the richer local sample thread; keep the longer one.
  const serverMessages = normalizeMessages(rawMessages, merged.avatar);
  merged.messages = serverMessages.length >= start.messages.length ? serverMessages : start.messages;
  if (!(merged.status in statusConfig)) merged.status = 'active';
  if (!(merged.priority in priorityConfig)) merged.priority = 'medium';
  return merged;
}

// --- Main Component ----------------------------------------------------------

export default function SupportConsole() {
  const [selectedId, setSelectedId] = useState<string>('1');
  // Phones show one pane at a time: the queue, or the open conversation.
  const [mobilePane, setMobilePane] = useState<'list' | 'chat'>('list');
  const [conversations, setConversations] = useState<Conversation[]>(() =>
    // Give every sample thread at least the customer's opening message so the agent has context offline.
    defaultConversations.map((c) =>
      c.messages.length
        ? c
        : { ...c, messages: [{ id: `${c.id}-m0`, type: 'customer', content: c.lastMessage, timestamp: c.timestamp, avatar: c.avatar }] },
    ),
  );
  const [backendOnline, setBackendOnline] = useState(false);
  const [backendChecked, setBackendChecked] = useState(false);
  const [sampleData, setSampleData] = useState(true);
  const [source, setSource] = useState<SupportSource | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [sending, setSending] = useState(false);
  const [drafting, setDrafting] = useState(false);
  const [draftResult, setDraftResult] = useState<SupportReplyResult | null>(null);
  const [agentError, setAgentError] = useState<string | null>(null);
  const [gapsAdded, setGapsAdded] = useState<Record<string, 'saving' | 'added' | 'error'>>({});
  const live = source?.source === 'gmail';

  const applyServerData = useCallback((src: SupportSource, data: unknown[]) => {
    setSource(src);
    setBackendOnline(true);
    if (src.source === 'gmail') {
      // Live inbox: the server is the whole truth, so no sample thread survives the merge.
      setConversations((prev) => {
        const byId = new Map(prev.map((c) => [c.id, c]));
        return data
          .filter((raw): raw is Record<string, unknown> => !!raw && typeof raw === 'object' && typeof (raw as { id?: unknown }).id === 'string')
          .map((raw) => normalizeConversation(raw, byId.get(raw.id as string)));
      });
      setSampleData(false);
    } else {
      setConversations((prev) => mergeById(prev, data, normalizeConversation));
      setSampleData(hasSampleRecords(data));
    }
  }, []);

  // Gmail is re-read at most once a minute on the server; poll at the same pace while the tab is visible.
  const load = useCallback(async () => {
    try {
      const [src, data] = await Promise.all([fetchSupportSource(), fetchSupportConversations()]);
      applyServerData(src, data);
    } catch {
      setBackendOnline(false);
    } finally {
      setBackendChecked(true);
    }
  }, [applyServerData]);
  usePolling(load, 60_000);

  const handleSyncNow = async () => {
    setSyncing(true);
    try {
      const src = await syncSupportInbox();
      applyServerData(src, await fetchSupportConversations());
    } catch (e) {
      setAgentError((e as Error).message);
    } finally {
      setSyncing(false);
    }
  };
  const [queueFilter, setQueueFilter] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [messageText, setMessageText] = useState('');
  const [escalations, setEscalations] = useState<EscalationTicket[]>(escalationTickets);
  const [headerFilter, setHeaderFilter] = useState<string>('all');
  const messagesEndRef = useRef<HTMLDivElement>(null);

  const selectedConversation = conversations.find((c) => c.id === selectedId) || conversations[0];
  const messages = selectedConversation?.messages ?? [];

  const updateConversation = (id: string, fn: (c: Conversation) => Conversation) =>
    setConversations((prev) => prev.map((c) => (c.id === id ? fn(c) : c)));

  // Auto-scroll to bottom on new messages. Scroll only the message pane's own
  // viewport: scrollIntoView also scrolls every overflow-hidden ancestor, which
  // pushed the whole console up and hid the conversation header and its menu.
  useEffect(() => {
    const viewport = messagesEndRef.current?.closest<HTMLElement>('[data-radix-scroll-area-viewport]');
    viewport?.scrollTo({ top: viewport.scrollHeight, behavior: 'smooth' });
  }, [messages.length, drafting]);

  // Reset agent draft state when switching conversations
  useEffect(() => {
    setDraftResult(null);
    setAgentError(null);
  }, [selectedId]);

  // Filter conversations
  const filteredConversations = conversations.filter((conv) => {
    const matchesFilter =
      queueFilter === 'all' ? true :
      queueFilter === 'active' ? conv.status === 'active' :
      queueFilter === 'waiting' ? conv.status === 'waiting' :
      queueFilter === 'resolved' ? conv.status === 'resolved' :
      queueFilter === 'escalated' ? conv.status === 'escalated' : true;

    const headerMatch =
      headerFilter === 'all' ? true :
      headerFilter === 'active' ? ['active', 'waiting'].includes(conv.status) :
      headerFilter === 'resolved' ? conv.status === 'resolved' :
      headerFilter === 'escalated' ? conv.status === 'escalated' : true;

    const matchesSearch = searchQuery === '' ||
      conv.userName.toLowerCase().includes(searchQuery.toLowerCase()) ||
      conv.email.toLowerCase().includes(searchQuery.toLowerCase()) ||
      conv.ticketNumber.toLowerCase().includes(searchQuery.toLowerCase());

    return matchesFilter && headerMatch && matchesSearch;
  });

  const handleSendMessage = async () => {
    const content = messageText.trim();
    if (!content || !selectedConversation || sending) return;
    const convId = selectedConversation.id;
    const agentName = draftResult?.source === 'claude' ? 'Support Agent (AI, approved)' : 'Operator';

    if (isEmailTicket(convId)) {
      // A real email: record it only once Gmail has accepted it, and keep the text if it fails.
      setSending(true);
      setAgentError(null);
      try {
        const sent = await sendSupportMessage(convId, content, agentName);
        const [msg] = normalizeMessages([sent], selectedConversation.avatar);
        updateConversation(convId, (c) => ({
          ...c,
          messages: [...c.messages, { ...msg, avatar: AGENT_AVATAR }],
          lastMessage: content,
          unread: 0,
          status: c.status === 'active' ? 'waiting' : c.status,
        }));
        setMessageText('');
        setDraftResult(null);
      } catch (e) {
        setAgentError(`Email not sent: ${(e as Error).message}`);
      } finally {
        setSending(false);
      }
      return;
    }

    const newMessage: ChatMessage = {
      id: `new-${Date.now()}`,
      type: 'agent',
      content,
      timestamp: new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', hour12: true }),
      agentName,
      avatar: AGENT_AVATAR,
    };
    updateConversation(convId, (c) => ({ ...c, messages: [...c.messages, newMessage], lastMessage: content, unread: 0 }));
    setMessageText('');
    setDraftResult(null);
    if (backendOnline) {
      sendSupportMessage(convId, content, agentName).catch((e: Error) => setAgentError(`Saved locally only: ${e.message}`));
    }
  };

  /** Ask the support agent for a grounded draft. The human reviews/edits, then sends. */
  const handleAgentDraft = async () => {
    if (!selectedConversation || drafting) return;
    setDrafting(true);
    setAgentError(null);
    try {
      const result = await requestSupportReply(selectedConversation.id, {
        messages: selectedConversation.messages,
        instructions: messageText.trim() || undefined, // anything typed is treated as guidance
      });
      setDraftResult(result);
      setMessageText(result.reply);
      if (result.sentiment && result.sentiment in { positive: 1, neutral: 1, negative: 1, very_negative: 1 }) {
        updateConversation(selectedConversation.id, (c) => ({ ...c, sentiment: result.sentiment as Sentiment }));
      }
    } catch (e) {
      setAgentError((e as Error).message);
    } finally {
      setDrafting(false);
    }
  };

  const handleEscalate = () => {
    if (!selectedConversation) return;
    const convId = selectedConversation.id;
    const reason = draftResult?.escalationReason ?? 'Escalated from console';
    updateConversation(convId, (c) => ({
      ...c,
      status: 'escalated',
      messages: [...c.messages, { id: `sys-${Date.now()}`, type: 'system', content: `Escalated to a human: ${reason}`, timestamp: '' }],
    }));
    if (backendOnline) escalateConversation(convId, reason).catch((e: Error) => setAgentError(e.message));
  };

  const handleResolve = () => {
    if (!selectedConversation) return;
    const convId = selectedConversation.id;
    updateConversation(convId, (c) => ({ ...c, status: 'resolved', unread: 0 }));
    if (backendOnline) setConversationStatus(convId, 'resolved').catch((e: Error) => setAgentError(e.message));
  };

  const handleClaimEscalation = (id: string) => {
    const conv = live ? conversations.find((c) => c.id === id) : undefined;
    if (conv) {
      // Live tickets: open the conversation; it leaves the queue when it's resolved.
      setSelectedId(conv.id);
      setMobilePane('chat');
      return;
    }
    setEscalations((prev) => prev.filter((e) => e.id !== id));
  };

  /** Turn a fact the agent was missing into a vault question for the owner to answer. */
  const handleAddGap = async (gap: string) => {
    setGapsAdded((prev) => ({ ...prev, [gap]: 'saving' }));
    try {
      await createVaultArticle({ title: gap.replace(/\?$/, ''), question: gap, category: 'support', status: 'needs_review' });
      setGapsAdded((prev) => ({ ...prev, [gap]: 'added' }));
    } catch {
      setGapsAdded((prev) => ({ ...prev, [gap]: 'error' }));
    }
  };

  const handleInsertCanned = (text: string) => {
    setMessageText((prev) => (prev ? prev + ' ' + text : text));
  };

  const escalatedCount = conversations.filter((c) => c.status === 'escalated').length;
  const onlineAgents = supportAgents.filter((a) => a.status === 'online').length;
  const tabCount = (key: string) => (key === 'all' ? conversations.length : conversations.filter((c) => c.status === key).length);
  const openCount = conversations.filter((c) => c.status === 'active' || c.status === 'waiting').length;
  const emailTicket = !!selectedConversation && isEmailTicket(selectedConversation.id);
  const sendBlocked = emailTicket && source?.canSend === false;

  // Live mode: the escalation queue is the escalated tickets themselves, nothing invented.
  const escalationQueue: EscalationTicket[] = live
    ? conversations
        .filter((c) => c.status === 'escalated')
        .map((c) => ({
          id: c.id,
          ticketNumber: c.ticketNumber,
          customer: c.userName,
          plan: c.plan,
          issue: c.subject || c.lastMessage,
          reason: '',
          waitingTime: c.timestamp,
          solutionsTried: [],
          severity: c.priority === 'critical' ? 'critical' : c.priority === 'high' ? 'high' : 'medium',
          assignedTeam: 'Support',
        }))
    : escalations;

  return (
    <div className="flex flex-col h-[calc(100dvh-56px)] md:h-screen overflow-hidden" style={{ backgroundColor: '#100E0C' }}>
      {/* -- Page Header Bar -- */}
      <motion.div
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ duration: 0.2 }}
        className="flex flex-col gap-2 lg:flex-row lg:items-center lg:justify-between px-4 md:px-6 py-3 shrink-0"
        style={{ backgroundColor: '#1A1714', borderBottom: '1px solid #2F2A25' }}
      >
        <div>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]" style={{ color: '#E2DCD3' }}>
            {live ? (
              <span className="inline-flex items-center gap-1.5">
                <Mail size={13} style={{ color: '#3FB0BB' }} />
                <span className="font-semibold" style={{ color: '#3FB0BB' }}>Gmail</span>
                <span className="truncate max-w-[200px]">{source?.account}</span>
              </span>
            ) : (
              <>
                <span className="font-semibold" style={{ color: '#3FB0BB' }}>{onlineAgents}</span> agents online
              </>
            )}
            <span style={{ color: '#FFC857' }}>·</span>
            <span className="font-semibold" style={{ color: '#3FB0BB' }}>{openCount}</span> open conversations
            <span style={{ color: '#FFC857' }}>·</span>
            <span className="font-semibold" style={{ color: '#FC814A' }}>{escalatedCount}</span> escalations
            <RuntimeBadge className="ml-2" />
          </div>
        </div>
        <div className="hidden lg:flex items-center gap-3">
          {/* Filter pills */}
          <div className="flex items-center gap-1 rounded-lg p-0.5" style={{ backgroundColor: 'rgba(255,255,255,0.1)' }}>
            {([
              { key: 'all', label: 'All' },
              { key: 'active', label: 'Active' },
              { key: 'resolved', label: 'Resolved' },
              { key: 'escalated', label: 'Escalated' },
            ] as const).map((tab, i) => (
              <motion.button
                key={tab.key}
                initial={{ opacity: 0, x: 12 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ delay: i * 0.03, duration: 0.2 }}
                onClick={() => setHeaderFilter(tab.key)}
                className={cn(
                  'px-3 py-1 rounded-md text-xs font-medium transition-all duration-150',
                  headerFilter === tab.key
                    ? 'bg-pretzel-pollen text-[#1C1406] font-semibold'
                    : 'text-slate-400 hover:text-slate-200 hover:bg-white/20'
                )}
              >
                {tab.label}
              </motion.button>
            ))}
          </div>
          {/* Search */}
          <div className="relative flex items-center">
            <Search size={14} className="absolute left-3 text-slate-400 pointer-events-none" />
            <input
              type="text"
              placeholder="Search conversations..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="w-56 h-9 pl-8 pr-3 text-sm rounded-lg outline-none transition-all"
              style={{ backgroundColor: 'rgba(255,255,255,0.12)', color: '#E2DCD3', border: 'none' }}
            />
          </div>
        </div>
      </motion.div>

      {/* -- Main Three-Column Layout -- */}
      {backendChecked && (sampleData || !backendOnline) && (
        <SampleDataNotice what="conversations" offline={!backendOnline} />
      )}
      {backendOnline && source?.configured && source.lastError && (
        <div role="alert" className="flex items-center gap-2 px-4 md:px-6 py-2 text-xs font-medium shrink-0 border-b border-red-400/20 bg-red-500/10 text-red-200">
          <AlertTriangle size={13} className="shrink-0 text-red-400" />
          <span className="min-w-0 truncate">
            Gmail sync failed{live ? ` (showing tickets from ${syncedAgo(source.lastSyncAt)})` : ''}: {source.lastError}
          </span>
        </div>
      )}
      {live && source?.canSend === false && (
        <div role="status" className="flex items-center gap-2 px-4 md:px-6 py-2 text-xs font-medium shrink-0 border-b border-amber-400/20 bg-amber-400/10 text-amber-200">
          <Mail size={13} className="shrink-0 text-amber-400" />
          Gmail is connected read-only, so replies can't be emailed. Re-authorize the Gmail token with the gmail.send scope.
        </div>
      )}
      <div className="flex flex-1 overflow-hidden">
        {/* -- Column 1: Chat Queue -- */}
        <div className={cn('w-full md:w-[280px] flex-col shrink-0', mobilePane === 'chat' ? 'hidden md:flex' : 'flex')} style={{ backgroundColor: '#1A1714', borderRight: '1px solid #2F2A25' }}>
          {/* Queue filter tabs */}
          <div className="sticky top-0 z-10 px-3 pt-2 pb-0" style={{ backgroundColor: '#1A1714', borderBottom: '1px solid #2F2A25' }}>
            <div className="flex gap-4 overflow-x-auto no-scrollbar">
              {filterTabs.map((tab) => (
                <button
                  key={tab.key}
                  onClick={() => setQueueFilter(tab.key)}
                  className={cn(
                    'shrink-0 whitespace-nowrap pb-2 text-xs font-medium border-b-2 transition-colors duration-150',
                    queueFilter === tab.key
                      ? 'text-pretzel-pollen border-pretzel-pollen'
                      : 'text-slate-500 border-transparent hover:text-slate-300'
                  )}
                >
                  {tab.label}{' '}
                  <span className="text-slate-400">({tabCount(tab.key)})</span>
                </button>
              ))}
            </div>
          </div>

          {/* Search */}
          <div className="px-3 py-2" style={{ borderBottom: '1px solid #2F2A25' }}>
            <div className="relative">
              <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2" style={{ color: '#8C8478' }} />
              <input
                type="text"
                placeholder="Search by name, ticket #, or keyword..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="w-full h-8 pl-8 pr-2 text-xs rounded-lg outline-none transition-all"
                style={{ backgroundColor: '#100E0C', color: '#F8F6F3', border: '1px solid #2F2A25' }}
              />
            </div>
          </div>

          {/* Conversation List */}
          <ScrollArea className="flex-1 min-h-0">
            <div className="py-1">
              {filteredConversations.map((conv, i) => (
                <motion.button
                  key={conv.id}
                  custom={i}
                  initial="hidden"
                  animate="visible"
                  variants={listItemStagger}
                  onClick={() => {
                    setSelectedId(conv.id);
                    setMobilePane('chat');
                  }}
                  className="w-full text-left px-4 py-3 transition-all duration-150 relative"
                  style={{
                    borderBottom: '1px solid #2F2A25',
                    borderLeft: `3px solid ${selectedId === conv.id ? '#3FB0BB' : 'transparent'}`,
                    backgroundColor: selectedId === conv.id ? 'rgba(23,126,137,0.08)' : 'transparent',
                  }}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <div className="relative shrink-0">
                        <img
                          src={conv.avatar}
                          alt={conv.userName}
                          className="w-8 h-8 rounded-full object-cover"
                        />
                        <span
                          className="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full border-2 border-slate-900"
                          style={{ backgroundColor: getStatusDotColor(conv.status) }}
                        />
                      </div>
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5">
                          <span className="text-[13px] font-semibold truncate" style={{ color: '#E2DCD3' }}>{conv.userName}</span>
                          {conv.unread > 0 && (
                            <span className="shrink-0 w-4 h-4 rounded-full bg-pretzel-pollen text-[#1C1406] text-[10px] font-semibold flex items-center justify-center">
                              {conv.unread}
                            </span>
                          )}
                        </div>
                      </div>
                    </div>
                    <span className="text-[11px] text-slate-400 shrink-0">{conv.timestamp}</span>
                  </div>
                  <div className="mt-1 flex items-center gap-1.5 pl-10">
                    <p className="text-xs truncate flex-1" style={{ color: '#8C8478' }}>{conv.lastMessage}</p>
                  </div>
                  <div className="mt-1.5 flex items-center gap-1 pl-10">
                    <span className={cn('text-[10px] px-1.5 py-0.5 rounded font-medium', priorityConfig[conv.priority].bg, priorityConfig[conv.priority].color)}>
                      {priorityConfig[conv.priority].label}
                    </span>
                    {(conv.tags ?? []).slice(0, 2).map((tag) => (
                      <span key={tag} className="text-[10px] px-1.5 py-0.5 rounded bg-slate-800/50 text-slate-400 font-medium">
                        {tag}
                      </span>
                    ))}
                  </div>
                </motion.button>
              ))}
            </div>
            {filteredConversations.length === 0 && (
              <div className="px-4 py-10 text-center text-xs" style={{ color: '#8C8478' }}>
                {conversations.length === 0
                  ? live
                    ? 'No support emails match the inbox filter yet.'
                    : 'No conversations.'
                  : 'Nothing in this view.'}
              </div>
            )}
          </ScrollArea>
          {live && (
            <div className="p-2 shrink-0" style={{ borderTop: '1px solid #2F2A25' }}>
              <button
                onClick={handleSyncNow}
                disabled={syncing}
                className="w-full py-2 text-xs font-medium rounded-lg transition-colors flex flex-col items-center justify-center gap-0.5 hover:bg-white/5 disabled:opacity-60"
                style={{ color: '#E2DCD3' }}
              >
                <span className="flex items-center gap-1.5">
                  <RefreshCw size={12} className={syncing ? 'animate-spin' : ''} />
                  {syncing ? 'Checking Gmail…' : 'Check Gmail now'}
                </span>
                <span className="text-[10px] text-slate-500">Synced {syncedAgo(source?.lastSyncAt ?? null)}</span>
              </button>
            </div>
          )}
        </div>

        {/* -- Column 2: Conversation Viewer -- */}
        {!selectedConversation ? (
          <div className={cn('flex-1 flex-col items-center justify-center gap-2 min-w-0 text-center px-6', mobilePane === 'list' ? 'hidden md:flex' : 'flex')} style={{ backgroundColor: '#100E0C' }}>
            <Inbox size={32} className="text-slate-500" />
            <p className="text-sm font-medium text-slate-300">No conversations yet</p>
            <p className="text-xs text-slate-500 max-w-sm">
              {live
                ? `Emails to ${source?.account ?? 'the support inbox'} that match "${source?.query ?? ''}" show up here.`
                : 'Conversations appear here once a ticket source is connected.'}
            </p>
          </div>
        ) : (
        <div className={cn('flex-1 flex-col min-w-0', mobilePane === 'list' ? 'hidden md:flex' : 'flex')} style={{ backgroundColor: '#100E0C' }}>
          {/* Conversation Header */}
          <div className="flex flex-wrap items-center justify-between gap-2 px-3 md:px-6 py-3 shrink-0" style={{ backgroundColor: '#1A1714', borderBottom: '1px solid #2F2A25' }}>
            <div className="flex items-center gap-3 min-w-0">
              <button
                onClick={() => setMobilePane('list')}
                className="md:hidden -ml-1 grid h-10 w-10 shrink-0 place-items-center rounded-lg text-slate-300 hover:bg-slate-800"
                aria-label="Back to conversations"
              >
                <ArrowLeft size={18} />
              </button>
              <div className="relative shrink-0">
                <img
                  src={selectedConversation.avatar}
                  alt={selectedConversation.userName}
                  className="w-10 h-10 rounded-full object-cover"
                />
                <span
                  className="absolute -bottom-0.5 -right-0.5 w-3 h-3 rounded-full border-2 border-slate-900"
                  style={{ backgroundColor: getStatusDotColor(selectedConversation.status) }}
                />
              </div>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                  <span className="text-base font-semibold text-white">{selectedConversation.userName}</span>
                  {selectedConversation.plan !== 'Unknown' && (
                    <span className={cn('text-[11px] px-2 py-0.5 rounded font-semibold', planColors[selectedConversation.plan] || 'bg-slate-800/50 text-slate-400')}>
                      {selectedConversation.plan}
                    </span>
                  )}
                  <span className={cn('text-xs', statusConfig[selectedConversation.status].color)}>
                    {statusConfig[selectedConversation.status].label}
                  </span>
                </div>
                <div className="flex items-center gap-2 text-xs text-slate-500 mt-0.5 min-w-0">
                  <span className="truncate">{selectedConversation.email}</span>
                  <span className="text-slate-300">-</span>
                  <span className="text-slate-400">{selectedConversation.ticketNumber}</span>
                </div>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="secondary" size="sm" className="h-9 md:h-8 text-xs gap-1.5">
                <UserCheck size={14} />
                Assign
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={handleEscalate}
                className="h-9 md:h-8 text-xs gap-1.5 border-amber-400/40 bg-transparent text-amber-400 hover:bg-amber-500/10"
              >
                <AlertTriangle size={14} />
                Escalate
              </Button>
              <Button size="sm" onClick={handleResolve} className="h-9 md:h-8 text-xs gap-1.5 bg-pretzel-pollen text-[#1C1406] font-semibold hover:bg-[#FFD47A]">
                <CheckCircle2 size={14} />
                Resolve
              </Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="ghost" size="icon" className="h-8 w-8">
                    <MoreVertical size={16} />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem>Transfer</DropdownMenuItem>
                  <DropdownMenuItem>Merge</DropdownMenuItem>
                  <DropdownMenuItem>Add Note</DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem className="text-red-400">Block</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          </div>

          {/* Message History */}
          <ScrollArea className="flex-1 min-h-0 px-6 py-4">
            <div className="flex flex-col gap-4">
              {messages.map((msg, i) => {
                if (msg.type === 'system') {
                  return (
                    <motion.div
                      key={msg.id}
                      custom={i}
                      initial="hidden"
                      animate="visible"
                      variants={messageStagger}
                      className="flex items-center gap-3 my-2"
                    >
                      <div className="flex-1 h-px" style={{ backgroundColor: '#2F2A25' }} />
                      <span className="text-xs whitespace-pre-line text-center" style={{ color: '#E2DCD3' }}>{msg.content}</span>
                      <div className="flex-1 h-px" style={{ backgroundColor: '#2F2A25' }} />
                    </motion.div>
                  );
                }

                if (msg.type === 'agent') {
                  return (
                    <motion.div
                      key={msg.id}
                      custom={i}
                      initial="hidden"
                      animate="visible"
                      variants={messageStagger}
                      className="flex items-end justify-end gap-2"
                    >
                      <div className="flex flex-col items-end max-w-[85%] md:max-w-[70%]">
                        <span className="text-[11px] text-violet-400 mb-0.5">{msg.agentName}</span>
                        <div className="bg-pretzel-teal text-white px-4 py-2.5 rounded-2xl rounded-tr-sm">
                          <p className="text-sm leading-relaxed whitespace-pre-line">{msg.content}</p>
                        </div>
                        {msg.cannedLabel && (
                          <span className="mt-1 text-[11px] px-2 py-0.5 rounded-full bg-violet-500/15 text-violet-400 font-medium">
                            Canned: {msg.cannedLabel}
                          </span>
                        )}
                        <span className="text-[11px] text-violet-300 mt-1">{msg.timestamp}</span>
                      </div>
                      <img src={msg.avatar} alt="" className="w-7 h-7 rounded-full object-cover self-end mb-5" />
                    </motion.div>
                  );
                }

                return (
                  <motion.div
                    key={msg.id}
                    custom={i}
                    initial="hidden"
                    animate="visible"
                    variants={messageStagger}
                    className="flex items-end gap-2"
                  >
                    <img src={selectedConversation.avatar} alt="" className="w-7 h-7 rounded-full object-cover self-end mb-5" />
                    <div className="max-w-[85%] md:max-w-[70%]">
                      <div className="bg-slate-900/40 border border-slate-800 px-4 py-2.5 rounded-2xl rounded-tl-sm">
                        <p className="text-sm text-slate-100 leading-relaxed whitespace-pre-line break-words">{msg.content}</p>
                      </div>
                      <span className="text-[11px] text-slate-400 mt-1 block">{msg.timestamp}</span>
                    </div>
                  </motion.div>
                );
              })}

              {/* Typing indicator */}
              {drafting && (
                <motion.div
                  initial={{ opacity: 0, y: 4 }}
                  animate={{ opacity: 1, y: 0 }}
                  className="flex items-end justify-end gap-2"
                >
                  <TypingIndicator />
                  <img src={AGENT_AVATAR} alt="" className="w-7 h-7 rounded-full object-cover self-end" />
                </motion.div>
              )}

              <div ref={messagesEndRef} />
            </div>
          </ScrollArea>

          {/* Reply Input */}
          <motion.div
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.2 }}
            className="shrink-0 px-6 py-3"
            style={{ backgroundColor: '#1A1714', borderTop: '1px solid #2F2A25' }}
          >
            <div className="flex items-start gap-3">
              <textarea
                value={messageText}
                onChange={(e) => {
                  setMessageText(e.target.value);
                }}
                onKeyDown={(e) => {
                  // Email tickets need Ctrl/⌘+Enter, so a stray Enter can't email a customer half a sentence.
                  const send = emailTicket ? e.key === 'Enter' && (e.metaKey || e.ctrlKey) : e.key === 'Enter' && !e.shiftKey;
                  if (send) {
                    e.preventDefault();
                    void handleSendMessage();
                  }
                }}
                placeholder="Type a reply — or type guidance and hit ✨ to have the agent draft it"
                rows={draftResult ? 4 : 1}
                className="flex-1 min-h-[40px] max-h-[120px] px-3 py-2 text-sm rounded-lg resize-none outline-none transition-all"
                style={{ backgroundColor: 'rgba(255,255,255,0.12)', color: '#E2DCD3', border: '1px solid rgba(255,200,87,0.3)' }}
              />
              <div className="flex items-center gap-1.5">
                {/* Canned responses */}
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <button className="h-8 w-8 flex items-center justify-center rounded-lg text-slate-500 hover:bg-slate-800/50 hover:text-slate-300 transition-colors">
                      <MessageSquare size={16} />
                    </button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="w-72">
                    {cannedResponses.map((group) => (
                      <div key={group.category}>
                        <div className="px-2 py-1.5 text-[11px] font-semibold text-slate-400 uppercase tracking-wider">
                          {group.category}
                        </div>
                        {group.items.map((item) => (
                          <DropdownMenuItem
                            key={item.label}
                            onClick={() => handleInsertCanned(item.text)}
                            className="flex flex-col items-start py-2"
                          >
                            <span className="text-[13px]">{item.label}</span>
                            <span className="text-[11px] text-slate-500 truncate max-w-[240px]">{item.text}</span>
                          </DropdownMenuItem>
                        ))}
                      </div>
                    ))}
                  </DropdownMenuContent>
                </DropdownMenu>

                <button className="h-8 w-8 flex items-center justify-center rounded-lg text-slate-500 hover:bg-slate-800/50 hover:text-slate-300 transition-colors">
                  <Paperclip size={16} />
                </button>
                <button
                  onClick={handleEscalate}
                  title="Escalate to a human"
                  className="h-8 w-8 flex items-center justify-center rounded-lg text-amber-400 hover:bg-amber-500/10 transition-colors"
                >
                  <AlertTriangle size={16} />
                </button>
                <button
                  onClick={handleAgentDraft}
                  disabled={drafting}
                  title="Draft reply with the support agent"
                  className="h-8 px-2.5 flex items-center justify-center gap-1 rounded-lg text-xs font-medium text-amber-300 hover:bg-amber-500/10 disabled:opacity-60 transition-colors"
                >
                  {drafting ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
                  {drafting ? 'Drafting…' : 'Draft'}
                </button>
                <motion.button
                  whileTap={{ scale: 0.95 }}
                  onClick={() => void handleSendMessage()}
                  disabled={!messageText.trim() || sending || sendBlocked}
                  title={emailTicket ? 'Send as email' : 'Send'}
                  className={cn(
                    'h-8 px-3 flex items-center justify-center gap-1 rounded-lg text-sm font-medium transition-all',
                    messageText.trim() && !sending && !sendBlocked
                      ? 'bg-pretzel-pollen text-[#1C1406] font-semibold hover:bg-[#FFD47A]'
                      : 'bg-slate-800/50 text-slate-400 cursor-not-allowed'
                  )}
                >
                  {sending ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
                </motion.button>
              </div>
            </div>
            {(draftResult || agentError) && (
              <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]" style={{ color: '#E2DCD3' }}>
                {agentError && <span className="text-red-300">Agent error: {agentError}</span>}
                {draftResult && <SourceTag source={draftResult.source} model={draftResult.model} />}
                {draftResult && draftResult.sources.length > 0 && <span>Grounded in: {draftResult.sources.join(', ')}</span>}
                {draftResult?.needsEscalation && (
                  <button onClick={handleEscalate} className="text-amber-300 underline underline-offset-2">
                    Agent recommends escalation{draftResult.escalationReason ? ` — ${draftResult.escalationReason}` : ''}
                  </button>
                )}
                {draftResult && <span className="opacity-70">Review, edit, then send.</span>}
              </div>
            )}
            {draftResult && ((draftResult.unconfirmedTopics?.length ?? 0) > 0 || (draftResult.knowledgeGaps?.length ?? 0) > 0) && (
              <div className="mt-2 rounded-lg px-3 py-2 text-[11px] space-y-1" style={{ background: 'rgba(255,200,87,0.07)', border: '1px solid rgba(255,200,87,0.2)', color: '#FFE3A3' }}>
                {(draftResult.unconfirmedTopics?.length ?? 0) > 0 && (
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-semibold">Not used, unconfirmed in the vault:</span>
                    {draftResult.unconfirmedTopics!.map((t) => (
                      <a key={t.id} href={`/admin/agents/vault?article=${encodeURIComponent(t.id)}`} target="_blank" rel="noreferrer" className="underline underline-offset-2 hover:text-white">
                        {t.title} → answer it
                      </a>
                    ))}
                  </div>
                )}
                {(draftResult.knowledgeGaps ?? []).map((gap) => (
                  <div key={gap} className="flex flex-wrap items-center gap-x-2">
                    <span><span className="font-semibold">Missing from the vault:</span> {gap}</span>
                    {gapsAdded[gap] === 'added' ? (
                      <span className="text-emerald-300">Added as a question</span>
                    ) : (
                      <button onClick={() => void handleAddGap(gap)} disabled={gapsAdded[gap] === 'saving'} className="underline underline-offset-2 hover:text-white disabled:opacity-60">
                        {gapsAdded[gap] === 'error' ? 'Retry adding' : 'Add as a question'}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
            {emailTicket && (
              <div className="mt-1.5 flex items-center gap-1.5 text-[11px]" style={{ color: '#8C8478' }}>
                <Mail size={11} />
                {sendBlocked
                  ? 'Read-only Gmail token: this reply cannot be emailed.'
                  : `Sends a real email to ${selectedConversation.email}. Ctrl/⌘ + Enter to send.`}
              </div>
            )}
          </motion.div>
        </div>
        )}

        {/* -- Column 3: Right Panel -- */}
        <div className="hidden xl:flex w-[320px] flex-col gap-4 p-4 overflow-y-auto shrink-0" style={{ backgroundColor: '#1A1714', borderLeft: '1px solid #2F2A25' }}>
          {/* Live: where tickets come from. Samples: the example agent roster. */}
          {live && source && (
            <div className="rounded-xl shadow-sm overflow-hidden" style={{ backgroundColor: '#1A1714', border: '1px solid #2F2A25' }}>
              <div className="flex items-center justify-between px-4 py-3" style={{ borderBottom: '1px solid #2F2A25' }}>
                <span className="text-sm font-semibold text-white flex items-center gap-2"><Mail size={14} /> Ticket source</span>
                <Badge className="bg-emerald-500/15 text-emerald-400 text-[11px]">Gmail · live</Badge>
              </div>
              <dl className="p-4 space-y-2 text-xs" style={{ color: '#E2DCD3' }}>
                <div className="flex justify-between gap-3"><dt className="text-slate-500">Inbox</dt><dd className="truncate">{source.account}</dd></div>
                <div className="flex justify-between gap-3"><dt className="text-slate-500">Threads</dt><dd>{source.threadCount}</dd></div>
                <div className="flex justify-between gap-3"><dt className="text-slate-500">Last sync</dt><dd>{syncedAgo(source.lastSyncAt)}</dd></div>
                <div className="flex justify-between gap-3">
                  <dt className="text-slate-500">Replies</dt>
                  <dd className={source.canSend === false ? 'text-amber-300' : ''}>
                    {source.canSend === false ? 'read-only token' : source.canSend ? 'sent from Gmail' : 'unknown'}
                  </dd>
                </div>
                <div>
                  <dt className="text-slate-500 mb-1">Filter</dt>
                  <dd className="font-mono text-[11px] break-words rounded p-2" style={{ backgroundColor: '#100E0C' }}>{source.query}</dd>
                </div>
              </dl>
            </div>
          )}
          {!live && (
          <motion.div
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3, delay: 0.1 }}
            className="rounded-xl shadow-sm overflow-hidden"
            style={{ backgroundColor: '#1A1714', border: '1px solid #2F2A25' }}
          >
            <div className="flex items-center justify-between px-4 py-3" style={{ borderBottom: '1px solid #2F2A25' }}>
              <div className="flex items-center gap-2">
                <span className="text-sm font-semibold text-white">Agent Status</span>
                <Badge className="bg-emerald-500/15 text-emerald-400 hover:bg-emerald-100 text-[11px]">
                  {onlineAgents}/15 Online
                </Badge>
              </div>
              <button className="text-xs text-emerald-400 font-medium hover:underline flex items-center gap-0.5">
                View All
                <ChevronDown size={12} className="-rotate-90" />
              </button>
            </div>
            <div className="p-3 space-y-2">
              {supportAgents.map((agent, i) => (
                <motion.div
                  key={agent.id}
                  custom={i}
                  initial="hidden"
                  animate="visible"
                  variants={rightPanelStagger}
                  className="flex items-center gap-3 p-2.5 rounded-lg transition-all cursor-pointer group"
                  style={{ backgroundColor: 'rgba(255,255,255,0.08)' }}
                >
                  <div className="relative shrink-0">
                    <img src={agent.avatar} alt={agent.name} className="w-9 h-9 rounded-full object-cover" />
                    <span
                      className={cn(
                        'absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full border-2 border-slate-900',
                        agent.status === 'online' && 'bg-emerald-500/100',
                        agent.status === 'busy' && 'bg-amber-500/100',
                        agent.status === 'offline' && 'bg-red-500/100'
                      )}
                    />
                    {agent.status === 'online' && (
                      <span className="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full bg-emerald-500/100 border-2 border-slate-900 animate-pulse" />
                    )}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="text-[13px] font-semibold text-white">{agent.number} - {agent.name}</span>
                    </div>
                    <p className="text-xs truncate" style={{ color: '#ABA295' }}>{agent.currentTask}</p>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <div className="flex flex-col items-end gap-1">
                      <div className="w-10 h-1 rounded-full overflow-hidden" style={{ backgroundColor: '#2F2A25' }}>
                        <motion.div
                          initial={{ width: 0 }}
                          animate={{ width: `${agent.load}%` }}
                          transition={{ duration: 0.5, delay: 0.2 + i * 0.04, ease: 'easeOut' }}
                          className={cn(
                            'h-full rounded-full',
                            agent.load < 60 ? 'bg-emerald-500/100' : agent.load < 85 ? 'bg-amber-500/100' : 'bg-red-500/100'
                          )}
                        />
                      </div>
                    </div>
                    <span className="w-5 h-5 rounded-full bg-slate-800/50 text-slate-400 text-[10px] font-medium flex items-center justify-center">
                      {agent.conversations}
                    </span>
                  </div>
                </motion.div>
              ))}
            </div>
          </motion.div>

          )}

          {/* Escalation Queue */}
          <motion.div
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3, delay: 0.2 }}
            className="rounded-xl shadow-sm overflow-hidden flex-1"
            style={{ backgroundColor: '#1A1714', border: '1px solid #2F2A25' }}
          >
            <div className="flex items-center justify-between px-4 py-3" style={{ borderBottom: '1px solid #2F2A25' }}>
              <div className="flex items-center gap-2">
                <span className="text-sm font-semibold text-white">Escalation Queue</span>
                <Badge className="bg-amber-500/15 text-amber-400 hover:bg-amber-500/15 text-[11px]">
                  {escalationQueue.length} pending
                </Badge>
              </div>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button className="text-xs text-slate-500 hover:text-slate-300 flex items-center gap-0.5">
                    All
                    <ChevronDown size={12} />
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem>All Severities</DropdownMenuItem>
                  <DropdownMenuItem>Critical</DropdownMenuItem>
                  <DropdownMenuItem>High</DropdownMenuItem>
                  <DropdownMenuItem>Medium</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
            <div className="p-3 space-y-2.5">
              <AnimatePresence mode="popLayout">
                {escalationQueue.map((ticket, i) => (
                  <motion.div
                    key={ticket.id}
                    custom={i}
                    initial="hidden"
                    animate="visible"
                    exit={{ opacity: 0, x: 100 }}
                    variants={rightPanelStagger}
                    layout
                    className={cn(
                      'p-3 rounded-lg border transition-all hover:shadow-sm',
                      severityConfig[ticket.severity].border,
                      severityConfig[ticket.severity].bg
                    )}
                  >
                    {/* Severity */}
                    <div className="flex items-center gap-1.5 mb-1.5">
                      <span className={cn('w-1.5 h-1.5 rounded-full', severityConfig[ticket.severity].dot)} />
                      <span className={cn('text-[10px] font-semibold uppercase tracking-wider', severityConfig[ticket.severity].color)}>
                        {severityConfig[ticket.severity].label}
                      </span>
                    </div>

                    {/* Ticket info */}
                    <div className="flex items-center gap-2 mb-1">
                      <span className="text-[13px] font-semibold text-white">{ticket.ticketNumber}</span>
                      <span className="text-xs text-white/70">{ticket.customer}</span>
{ticket.plan !== 'Unknown' && (
                      <span className={cn('text-[10px] px-1.5 py-0.5 rounded font-medium', planColors[ticket.plan] || 'bg-slate-800/50 text-slate-400')}>
                        {ticket.plan}
                      </span>
                      )}
                    </div>

                    {/* Issue */}
                    <p className="text-[13px] mb-1.5 line-clamp-2" style={{ color: '#E2DCD3' }}>{ticket.issue}</p>

                    {/* Meta */}
                    <div className="flex items-center gap-2 mb-2.5">
                      <span className="text-[11px] text-slate-400 flex items-center gap-1">
                        <Clock size={10} />
                        {ticket.waitingTime}
                      </span>
                      <span className="text-[11px] px-1.5 py-0.5 rounded bg-slate-800/50 text-slate-400 font-medium">
                        {ticket.assignedTeam}
                      </span>
                    </div>

                    {/* Solutions tried */}
                    {ticket.solutionsTried.length > 0 && (
                    <div className="mb-2.5">
                      <span className="text-[10px] text-slate-400 font-medium uppercase tracking-wider">Solutions tried:</span>
                      <div className="mt-0.5 space-y-0.5">
                        {ticket.solutionsTried.map((solution, idx) => (
                          <div key={idx} className="flex items-center gap-1 text-[11px] text-slate-500">
                            <Check size={10} className="text-emerald-500 shrink-0" />
                            {solution}
                          </div>
                        ))}
                      </div>
                    </div>
                    )}

                    {/* Actions */}
                    <div className="flex items-center gap-1.5">
                      <Button
                        size="sm"
                        className="h-7 text-[11px] gap-1 bg-emerald-600 hover:bg-emerald-500"
                        onClick={() => handleClaimEscalation(ticket.id)}
                      >
                        <ArrowUpCircle size={12} />
                        {live ? 'Open' : 'Claim'}
                      </Button>
                      <Button variant="outline" size="sm" className="h-7 text-[11px]">
                        Assign
                      </Button>
                      <Button variant="ghost" size="sm" className="h-7 text-[11px] text-slate-500">
                        View
                      </Button>
                    </div>
                  </motion.div>
                ))}
              </AnimatePresence>

              {escalationQueue.length === 0 && (
                <motion.div
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  className="flex flex-col items-center justify-center py-8 text-center"
                >
                  <CheckCircle2 size={32} className="text-emerald-400 mb-2" />
                  <p className="text-sm font-medium text-slate-400">All caught up!</p>
                  <p className="text-xs text-slate-400 mt-0.5">No pending escalations</p>
                </motion.div>
              )}
            </div>
          </motion.div>
        </div>
      </div>
    </div>
  );
}

