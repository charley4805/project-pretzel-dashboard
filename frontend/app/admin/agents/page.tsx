'use client';

/**
 * Agents → Overview (the command center).
 *
 * Everything on this page comes from GET /api/admin/agents/overview: real counts
 * from the support inbox, the social queue, X mentions, the sales pipeline and
 * the orchestrator. There is no sample data; an empty engine shows as zero and
 * says what to connect.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { motion } from 'framer-motion';
import {
  AlertTriangle, AtSign, Bot, CalendarCheck, CheckCircle2, ChevronRight, CircleDashed, Gauge,
  Headphones, Inbox, Mail, Megaphone, MessageSquareReply, Plug, RefreshCw, Send, Share2, Target, Users, WifiOff,
} from 'lucide-react';
import { usePolling } from '@/lib/use-polling';
import { fetchAgentsOverview, type AgentRecord, type AgentsOverview, type EngineStatus } from '@/lib/api';
import { RuntimeBadge } from '@/components/agents/runtime-badge';
import { GoalSummaryCard } from '@/components/agents/goal-summary-card';
import { cn } from '@/lib/utils';

type AgentKind = AgentRecord['type'];
type ActivityFilter = 'all' | AgentKind;

const TYPE_STYLE: Record<AgentKind, { label: string; icon: typeof Headphones; color: string; bg: string }> = {
  support: { label: 'Support', icon: Headphones, color: '#3FB0BB', bg: 'rgba(63,176,187,0.14)' },
  social: { label: 'Social', icon: Share2, color: '#38bdf8', bg: 'rgba(56,189,248,0.14)' },
  leadgen: { label: 'Sales', icon: Target, color: '#34d399', bg: 'rgba(52,211,153,0.14)' },
  orchestrator: { label: 'Orchestrator', icon: Gauge, color: '#FFC857', bg: 'rgba(255,200,87,0.14)' },
};

const STATUS_DOT: Record<AgentRecord['status'], string> = {
  online: 'bg-emerald-400', busy: 'bg-sky-400', warning: 'bg-amber-400', error: 'bg-red-400', offline: 'bg-slate-500', idle: 'bg-slate-400',
};

const ENGINES: { key: keyof AgentsOverview['engines']; label: string; icon: typeof Headphones; href: string }[] = [
  { key: 'orchestrator', label: 'Growth Orchestrator', icon: Gauge, href: '/admin/agents/orchestrator' },
  { key: 'socialAutopilot', label: 'Social autopilot', icon: Megaphone, href: '/admin/agents/social' },
  { key: 'engagement', label: 'X engagement', icon: AtSign, href: '/admin/agents/social?tab=engagement' },
  { key: 'outreach', label: 'Cold email outreach', icon: Send, href: '/admin/agents/leads' },
  { key: 'supportInbox', label: 'Support inbox (Gmail)', icon: Inbox, href: '/admin/agents/support' },
];

const fadeUp = {
  hidden: { opacity: 0, y: 10 },
  show: { opacity: 1, y: 0, transition: { duration: 0.3 } },
};

function Kpi({ label, value, sub, icon: Icon, href, tone = '#3FB0BB', alert }: {
  label: string; value: string; sub?: string; icon: typeof Headphones; href: string; tone?: string; alert?: boolean;
}) {
  return (
    <motion.div variants={fadeUp}>
      <Link href={href}
        className={cn('block rounded-xl border bg-[#1A1714] p-4 transition-colors hover:border-slate-600',
          alert ? 'border-amber-500/40' : 'border-[#2F2A25]')}>
        <div className="flex items-center justify-between">
          <span className="text-[12px] text-slate-400">{label}</span>
          <span className="grid h-7 w-7 place-items-center rounded-lg" style={{ backgroundColor: `${tone}22` }}>
            <Icon size={14} style={{ color: tone }} />
          </span>
        </div>
        <div className="mt-2 text-2xl font-bold tracking-tight text-slate-50">{value}</div>
        {sub && <div className={cn('mt-0.5 text-[11px]', alert ? 'text-amber-300' : 'text-slate-500')}>{sub}</div>}
      </Link>
    </motion.div>
  );
}

function EngineRow({ label, icon: Icon, href, engine }: { label: string; icon: typeof Headphones; href: string; engine?: EngineStatus }) {
  const on = !!engine?.on;
  const blockers = engine?.blockers ?? [];
  return (
    <Link href={href} className="flex items-start gap-3 rounded-lg px-3 py-2.5 hover:bg-white/[0.03]">
      <Icon size={16} className={cn('mt-0.5 shrink-0', on ? 'text-emerald-400' : 'text-slate-500')} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="text-[13px] font-medium text-slate-100">{label}</span>
          {on
            ? <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-emerald-400"><CheckCircle2 size={11} /> On</span>
            : <span className="inline-flex items-center gap-1 text-[10px] font-semibold text-slate-500"><CircleDashed size={11} /> Off</span>}
        </div>
        {engine?.detail && <p className="truncate text-[12px] text-slate-400">{engine.detail}</p>}
        {engine?.publisher && <p className="text-[11px] text-slate-500">Publishing via {engine.publisher}</p>}
        {blockers.length > 0 && (
          <ul className="mt-1 space-y-0.5">
            {blockers.map((b) => (
              <li key={b} className="flex items-start gap-1 text-[11px] text-amber-300"><AlertTriangle size={11} className="mt-0.5 shrink-0" /> {b}</li>
            ))}
          </ul>
        )}
      </div>
      <ChevronRight size={14} className="mt-1 shrink-0 text-slate-600" />
    </Link>
  );
}

export default function Overview() {
  const [overview, setOverview] = useState<AgentsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState<ActivityFilter>('all');

  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await fetchAgentsOverview();
      if (mounted.current) { setOverview(data); setError(null); }
    } catch (e) {
      if (mounted.current) setError((e as Error).message);
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, []);
  usePolling(load, 30_000);

  const k = overview?.kpis;
  const n = (v: number | undefined | null) => (v == null ? '—' : v.toLocaleString());
  const activity = (overview?.recent_activity ?? []).filter((a) => filter === 'all' || a.agentType === filter);

  return (
    <div className="px-4 py-5 md:p-8">
      <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-xl font-bold tracking-tight text-slate-50 sm:text-2xl">Agent Overview</h1>
            <RuntimeBadge />
          </div>
          <p className="mt-1 text-[13px] text-slate-500">Live numbers from every engine. Zero means zero: nothing here is sample data.</p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/admin/agents/settings" className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800/50">
            <Plug size={12} /> Connections
          </Link>
          <button onClick={load} disabled={loading} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 px-3 py-2 text-xs text-slate-300 hover:bg-slate-800/50 disabled:opacity-50">
            <RefreshCw size={12} className={loading ? 'animate-spin' : ''} /> Refresh
          </button>
        </div>
      </div>

      <GoalSummaryCard />

      {error && !overview && (
        <div role="alert" className="mb-6 flex items-center gap-2 rounded-xl border border-red-900/60 bg-red-950/20 px-4 py-3 text-[13px] text-red-200">
          <WifiOff size={15} className="text-red-400" /> The agents backend is unreachable: {error}
        </div>
      )}

      <motion.div initial="hidden" animate="show" transition={{ staggerChildren: 0.04 }}
        className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Kpi label="Open support tickets" value={n(k?.openTickets)} icon={Headphones} href="/admin/agents/support"
          sub={k ? (k.ticketSource === 'gmail' ? `${k.escalatedTickets} escalated` : 'Gmail not connected') : undefined}
          alert={!!k && (k.escalatedTickets > 0 || k.ticketSource !== 'gmail')} />
        <Kpi label="Posts awaiting approval" value={n(k?.postsAwaitingApproval)} icon={CalendarCheck} href="/admin/agents/social" tone="#38bdf8"
          sub={k ? `${k.postsScheduled} scheduled` : undefined} alert={!!k && k.postsAwaitingApproval > 0} />
        <Kpi label="Posts published (7 days)" value={n(k?.postsPublishedWeek)} icon={Megaphone} href="/admin/agents/social" tone="#38bdf8"
          sub={k ? `${k.activeCampaigns} active campaign${k.activeCampaigns === 1 ? '' : 's'}` : undefined} />
        <Kpi label="X mentions to answer" value={n(k?.openMentions)} icon={MessageSquareReply} href="/admin/agents/social?tab=engagement" tone="#38bdf8"
          alert={!!k && k.openMentions > 0} />
        <Kpi label="Leads in pipeline" value={n(k?.leads)} icon={Users} href="/admin/agents/leads" tone="#34d399"
          sub={k && k.leads === 0 ? 'Import prospects to start' : undefined} alert={!!k && k.leads === 0} />
        <Kpi label="Cold emails today" value={k ? `${k.emailsSentToday}/${k.emailDailyCap}` : '—'} icon={Mail} href="/admin/agents/leads" tone="#34d399"
          sub={k ? `${k.emailsAwaitingApproval} awaiting approval` : undefined} alert={!!k && k.emailsAwaitingApproval > 0} />
        <Kpi label="Sales replies (month)" value={n(k?.repliesThisMonth)} icon={MessageSquareReply} href="/admin/agents/leads" tone="#34d399"
          sub={k?.replyRate != null ? `${k.replyRate}% reply rate` : 'No sends yet'} />
        <Kpi label="Agents" value={overview ? `${overview.summary.online + overview.summary.busy}/${overview.summary.total}` : '—'} icon={Bot}
          href="/admin/agents/settings" tone="#FFC857" sub="online" />
      </motion.div>

      <div className="mt-6 grid gap-6 lg:grid-cols-5">
        <section className="rounded-xl border border-[#2F2A25] bg-[#1A1714] p-3 lg:col-span-2">
          <h2 className="px-3 pb-2 pt-1 text-sm font-semibold text-slate-200">Engines</h2>
          {ENGINES.map((e) => <EngineRow key={e.key} label={e.label} icon={e.icon} href={e.href} engine={overview?.engines[e.key]} />)}
        </section>

        <section className="rounded-xl border border-[#2F2A25] bg-[#1A1714] p-4 lg:col-span-3">
          <h2 className="text-sm font-semibold text-slate-200">Agent roster</h2>
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            {(overview?.agents ?? []).map((a) => {
              const t = TYPE_STYLE[a.type] ?? TYPE_STYLE.support;
              return (
                <div key={a.id} className="flex items-start gap-3 rounded-lg border border-[#2F2A25] bg-black/10 p-3">
                  <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg" style={{ backgroundColor: t.bg }}>
                    <t.icon size={15} style={{ color: t.color }} />
                  </span>
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className={cn('h-1.5 w-1.5 rounded-full', STATUS_DOT[a.status] ?? 'bg-slate-500')} />
                      <span className="text-[13px] font-medium text-slate-100">{a.name}</span>
                      <span className="text-[10px] text-slate-500">{a.status}</span>
                    </div>
                    {a.description && <p className="mt-0.5 text-[11px] leading-snug text-slate-400">{a.description}</p>}
                  </div>
                </div>
              );
            })}
            {!overview && !error && <p className="text-[12px] text-slate-500">Loading…</p>}
          </div>
        </section>
      </div>

      <section className="mt-6 rounded-xl border border-[#2F2A25] bg-[#1A1714] p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-200">Recent activity</h2>
          <div className="flex gap-1 rounded-lg bg-white/5 p-0.5">
            {(['all', 'support', 'social', 'leadgen', 'orchestrator'] as const).map((f) => (
              <button key={f} onClick={() => setFilter(f)}
                className={cn('rounded-md px-2.5 py-1 text-[11px] font-medium',
                  filter === f ? 'bg-pretzel-pollen text-[#1C1406]' : 'text-slate-400 hover:text-slate-200')}>
                {f === 'all' ? 'All' : TYPE_STYLE[f].label}
              </button>
            ))}
          </div>
        </div>
        <ul className="mt-3 divide-y divide-[#2F2A25]">
          {activity.map((a) => {
            const t = TYPE_STYLE[a.agentType] ?? TYPE_STYLE.support;
            return (
              <li key={a.id} className="flex items-start gap-3 py-2.5">
                <span className="mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-lg" style={{ backgroundColor: t.bg }}>
                  <t.icon size={13} style={{ color: t.color }} />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="text-[13px] text-slate-200"><span className="font-medium">{a.agentName}</span> {a.action}</p>
                  {a.detail && <p className="truncate text-[12px] text-slate-500">{a.detail}</p>}
                </div>
                <span className="shrink-0 text-[11px] text-slate-500">{a.timestamp}</span>
              </li>
            );
          })}
          {overview && activity.length === 0 && (
            <li className="py-8 text-center text-[12px] text-slate-500">
              No activity yet. It appears here as agents draft replies, posts and emails (kept since the last backend restart).
            </li>
          )}
        </ul>
      </section>
    </div>
  );
}
