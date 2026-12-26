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
  defined,
  AgentApiError,
  type SupportReplyResult,
  type SupportSource,
} from '@/lib/api';
import { usePolling } from '@/lib/use-polling';
import { addKbGap } from '@/lib/knowledge';
import Link from 'next/link';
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

// --- Display config ----------------------------------------------------------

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

// Tone snippets only: anything factual (refund windows, timelines) must come from the vault via the agent.
const cannedResponses = [
  { category: 'Greetings', items: [
    { label: 'Welcome greeting', text: 'Hi! Thanks for reaching out to Project Pretzel support.' },
    { label: 'Looking into it', text: "Thanks for the details. I'm looking into this now and will get back to you shortly." },
  ]},
  { category: 'Closing', items: [
    { label: 'Anything else?', text: 'Is there anything else I can help you with?' },
    { label: 'Thank you', text: 'Thanks for reaching out! If anything else comes up, just reply to this email.' },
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
  // Keep locally-appended messages until the server catches up.
  const serverMessages = normalizeMessages(rawMessages, merged.avatar);
  merged.messages = serverMessages.length >= start.messages.length ? serverMessages : start.messages;
  if (!(merged.status in statusConfig)) merged.status = 'active';
  if (!(merged.priority in priorityConfig)) merged.priority = 'medium';
  return merged;
}

// --- Main Component ----------------------------------------------------------

export default function SupportConsole() {
  const [selectedId, setSelectedId] = useState<string>('');
  // Phones show one pane at a time: the queue, or the open conversation.
  const [mobilePane, setMobilePane] = useState<'list' | 'chat'>('list');
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [backendOnline, setBackendOnline] = useState(false);
  const [backendChecked, setBackendChecked] = useState(false);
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
    // The server is the whole truth: Gmail tickets plus web-chat conversations. Nothing is invented here.
    setConversations((prev) => {
      const byId = new Map(prev.map((c) => [c.id, c]));
      return data
        .filter((raw): raw is Record<string, unknown> => !!raw && typeof raw === 'object' && typeof (raw as { id?: unknown }).id === 'string')
        .map((raw) => normalizeConversation(raw, byId.get(raw.id as string)));
    });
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
    // Escalations are the escalated tickets themselves: open the conversation; it leaves the queue once resolved.
    if (!conversations.some((c) => c.id === id)) return;
    setSelectedId(id);
    setMobilePane('chat');
  };

  /** Turn a fact the agent was missing into a draft question in the knowledge base (the vault until it is set up). */
  const handleAddGap = async (gap: string) => {
    setGapsAdded((prev) => ({ ...prev, [gap]: 'saving' }));
    try {
      try {
        await addKbGap(gap, 'support');
      } catch (e) {
        if (!(e instanceof AgentApiError) || e.status !== 503) throw e;
        await createVaultArticle({ title: gap.replace(/\?$/, ''), question: gap, category: 'support', status: 'needs_review' });
      }
      setGapsAdded((prev) => ({ ...prev, [gap]: 'added' }));
    } catch {
      setGapsAdded((prev) => ({ ...prev, [gap]: 'error' }));
    }
  };

  const handleInsertCanned = (text: string) => {
    setMessageText((prev) => (prev ? prev + ' ' + text : text));
  };

  const escalatedCount = conversations.filter((c) => c.status === 'escalated').length;
  const tabCount = (key: string) => (key === 'all' ? conversations.length : conversations.filter((c) => c.status === key).length);
  const openCount = conversations.filter((c) => c.status === 'active' || c.status === 'waiting').length;
  const emailTicket = !!selectedConversation && isEmailTicket(selectedConversation.id);
  const sendBlocked = emailTicket && source?.canSend === false;

  // The escalation queue is the escalated tickets themselves, nothing invented.
  const escalationQueue: EscalationTicket[] = conversations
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
        }));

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
              <span className="inline-flex items-center gap-1.5 text-amber-300">
                <Mail size={13} /> Gmail not connected
              </span>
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
      {backendChecked && !backendOnline && (
        <div role="alert" className="flex items-center gap-2 px-4 md:px-6 py-2 text-xs font-medium shrink-0 border-b border-red-400/20 bg-red-500/10 text-red-200">
          <AlertTriangle size={13} className="shrink-0 text-red-400" />
          The agents backend is unreachable, so no tickets can be loaded.
        </div>
      )}
      {backendOnline && source && !source.configured && (
        <div role="status" className="flex flex-wrap items-center gap-2 px-4 md:px-6 py-2 text-xs font-medium shrink-0 border-b border-amber-400/20 bg-amber-400/10 text-amber-200">
          <Mail size={13} className="shrink-0 text-amber-400" />
          No ticket source is connected, so only website chat conversations appear here.
          <Link href="/admin/agents/settings" className="underline underline-offset-2 hover:text-white">Connect Gmail in Settings → Connections</Link>
        </div>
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
            {draftResult?.expert && !draftResult.expert.passed && (
              <div className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200 space-y-1">
                <p className="font-semibold">Product expert did not pass this draft. Check it before sending.</p>
                {draftResult.expert.issues.map((issue) => <p key={issue}>{issue}</p>)}
              </div>
            )}
            {draftResult && ((draftResult.unconfirmedTopics?.length ?? 0) > 0 || (draftResult.knowledgeGaps?.length ?? 0) > 0) && (
              <div className="mt-2 rounded-lg px-3 py-2 text-[11px] space-y-1" style={{ background: 'rgba(255,200,87,0.07)', border: '1px solid rgba(255,200,87,0.2)', color: '#FFE3A3' }}>
                {(draftResult.unconfirmedTopics?.length ?? 0) > 0 && (
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="font-semibold">Not used, not approved yet:</span>
                    {draftResult.unconfirmedTopics!.map((t) => (
                      <a key={t.id} href={t.source === 'kb' ? `/admin/agents/knowledge?doc=${encodeURIComponent(t.id)}` : `/admin/agents/vault?article=${encodeURIComponent(t.id)}`} target="_blank" rel="noreferrer" className="underline underline-offset-2 hover:text-white">
                        {t.title} → answer it
                      </a>
                    ))}
                  </div>
                )}
                {(draftResult.knowledgeGaps ?? []).map((gap) => (
                  <div key={gap} className="flex flex-wrap items-center gap-x-2">
                    <span><span className="font-semibold">Missing from the knowledge base:</span> {gap}</span>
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
          {/* Where tickets come from. */}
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
            <div className="rounded-xl shadow-sm overflow-hidden" style={{ backgroundColor: '#1A1714', border: '1px solid #2F2A25' }}>
              <div className="flex items-center justify-between px-4 py-3" style={{ borderBottom: '1px solid #2F2A25' }}>
                <span className="text-sm font-semibold text-white flex items-center gap-2"><Mail size={14} /> Ticket source</span>
                <Badge className="bg-amber-500/15 text-amber-400 text-[11px]">Not connected</Badge>
              </div>
              <div className="p-4 space-y-2 text-xs" style={{ color: '#E2DCD3' }}>
                <p>Support tickets are pulled from the Gmail inbox. Set <code className="font-mono">GMAIL_CLIENT_ID</code>, <code className="font-mono">GMAIL_CLIENT_SECRET</code> and <code className="font-mono">GMAIL_REFRESH_TOKEN</code> on the backend service (with the gmail.send scope, so replies can be sent).</p>
                <Link href="/admin/agents/settings" className="inline-block text-pretzel-pollen hover:underline">Open Settings → Connections</Link>
              </div>
            </div>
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
                        Open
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

