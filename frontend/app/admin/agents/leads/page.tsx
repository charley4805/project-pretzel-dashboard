'use client';

/**
 * Agents → Sales pipeline.
 *
 *   Import     prospects from a CSV (Apollo, a trade directory, a list you built) or Pretzel.io free accounts
 *   Pipeline   every lead, its score, stage and sequence position
 *   Outreach   cold emails the Sales Outreach Agent drafted: edit, approve, send, or reject
 *
 * Sending goes through the Gmail account and is gated by compliance basics
 * (postal address, one-click unsubscribe, send scope). Replies, bounces and opt-outs
 * are read back from Gmail and stop the sequence. No sample data anywhere.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import {
  AlertTriangle, Ban, CheckCircle2, Clock, FileUp, HeartPulse, Loader2, Mail, Play, RefreshCw, Search, Send,
  Globe, Settings2, ShieldAlert, Sparkles, Target, Trash2, Upload, Users, X,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { RuntimeBadge, SourceTag } from '@/components/agents/runtime-badge';
import {
  approveSalesEmail, deleteLead, draftSalesEmail, fetchLeads, fetchSalesMessages, fetchSalesStatus, importLeads,
  importPretzelUsers, rejectSalesEmail, researchLead, resetSalesBreaker, runSales, scoreLead, suppressEmail, updateLeadStage,
  type ImportResult, type LeadResearch, type MailboxHealth, type LeadRecord, type LeadStage, type OutreachMessage, type SalesStatus,
} from '@/lib/api';

type TabKey = 'outreach' | 'pipeline' | 'import';

const STAGES: { key: LeadStage; label: string; tone: string }[] = [
  { key: 'discovered', label: 'Discovered', tone: 'text-slate-300' },
  { key: 'qualified', label: 'Qualified', tone: 'text-sky-300' },
  { key: 'contacted', label: 'Contacted', tone: 'text-amber-300' },
  { key: 'responded', label: 'Responded', tone: 'text-emerald-300' },
  { key: 'meeting_scheduled', label: 'Meeting', tone: 'text-emerald-300' },
  { key: 'converted', label: 'Converted', tone: 'text-emerald-200' },
  { key: 'lost', label: 'Lost', tone: 'text-slate-500' },
];
const STAGE_LABEL = Object.fromEntries(STAGES.map((s) => [s.key, s.label])) as Record<LeadStage, string>;

const field = 'w-full rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-[13px] text-slate-100 outline-none focus:border-pretzel-pollen/60';

function when(iso?: string | null) {
  if (!iso) return '—';
  return new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

function scoreTone(s: number | null) {
  if (s == null) return 'text-slate-500';
  return s >= 70 ? 'text-emerald-400' : s >= 50 ? 'text-amber-400' : 'text-slate-400';
}

// ── Outreach queue ──────────────────────────────────────────

const RESEARCH_NOTE: Partial<Record<LeadResearch['status'], string>> = {
  existing_user: 'Existing Pretzel user: no website research needed.',
  free_mail: 'Personal email address, no company website to read.',
  no_domain: 'No company website on file.',
  blocked: 'Website resolves to a private address, so it was not fetched.',
  robots: "The site's robots.txt asks bots not to read it.",
  unreachable: 'Website could not be reached.',
  empty: 'Website had no readable text.',
  error: 'Research failed.',
};

/** What the agent learned from the lead's website, so the operator can check the opening line against it. */
function ResearchNote({ lead, onChanged }: { lead: LeadRecord; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const r = lead.research;

  const refresh = async () => {
    setBusy(true);
    setError(null);
    try {
      await researchLead(lead.id);
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-2 rounded-lg border border-[#2F2A25] bg-slate-950/40 px-3 py-2 text-[12px] text-slate-300" data-testid="lead-research">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 font-semibold text-slate-200">
          <Globe size={13} /> Website research
          {r?.url && <a href={r.url} target="_blank" rel="noreferrer" className="font-normal text-slate-500 underline">{r.host}</a>}
        </span>
        <button type="button" onClick={refresh} disabled={busy} className="flex items-center gap-1 text-[11px] text-slate-400 hover:text-slate-200 disabled:opacity-50">
          {busy ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />} {r ? 'Research again' : 'Research now'}
        </button>
      </div>
      {!r && <p className="mt-1 text-slate-500">Not researched. The first email was written from the lead record alone.</p>}
      {r && r.status !== 'ok' && <p className="mt-1 text-slate-500">{RESEARCH_NOTE[r.status] ?? r.status}{r.error ? ` (${r.error})` : ''}</p>}
      {r?.status === 'ok' && (
        <>
          {r.summary && <p className="mt-1 text-slate-500" title="Claude's one-line summary. Not given to the email writer.">{r.summary}</p>}
          {r.facts && r.facts.length > 0 ? (
            <>
              <p className="mt-1 text-[11px] text-slate-500">Quoted word for word from their site (the only research the writer sees):</p>
              <ul className="mt-0.5 list-disc space-y-0.5 pl-5">
                {r.facts.map((f) => (
                  <li key={f.quote}>
                    &ldquo;{f.quote}&rdquo; <a href={f.url} target="_blank" rel="noreferrer" className="text-slate-500 underline">source</a>
                  </li>
                ))}
              </ul>
            </>
          ) : <p className="mt-1 text-slate-500">No facts could be quoted word-for-word from the site.</p>}
          {r.refreshError && <p className="mt-1 text-[11px] text-amber-300/80">Last refresh failed ({r.refreshError}); showing the earlier result.</p>}
          {!!r.dropped && <p className="mt-1 text-[11px] text-slate-500">{r.dropped} claimed fact(s) dropped: not found on the page.</p>}
        </>
      )}
      {error && <p className="mt-1 text-red-400">{error}</p>}
    </div>
  );
}

function DraftCard({ m, lead, blocked, onChanged }: { m: OutreachMessage; lead?: LeadRecord; blocked: boolean; onChanged: () => void }) {
  const [subject, setSubject] = useState(m.subject);
  const [body, setBody] = useState(m.body);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(m.error ?? null);

  const act = async (kind: 'send' | 'approve' | 'reject') => {
    setBusy(kind);
    setError(null);
    try {
      if (kind === 'reject') await rejectSalesEmail(m.id);
      else await approveSalesEmail(m.id, { subject, body, sendNow: kind === 'send' });
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="rounded-xl border border-[#2F2A25] bg-[#1A1714] p-4" data-testid={`draft-${m.id}`}>
      <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
        <div className="text-slate-300">
          <span className="font-semibold text-slate-100">{m.toName || lead?.name || m.to}</span>
          <span className="text-slate-500"> &lt;{m.to}&gt;</span>
          {lead?.company && <span className="text-slate-500"> · {lead.company}</span>}
        </div>
        <div className="flex items-center gap-2">
          <span className="rounded bg-slate-800/70 px-1.5 py-0.5 text-[10px] text-slate-300">Touch {m.touch}</span>
          {m.angle && (
            <span className="rounded bg-sky-500/10 px-1.5 py-0.5 text-[10px] text-sky-300"
              title="The opening the learning loop is testing for this lead (Orchestrator → What's working)">
              Opening: {m.angle}
            </span>
          )}
          <SourceTag source={m.source} model={null} />
        </div>
      </div>
      {m.outcomeUnknown && (
        <p className="mt-2 flex items-start gap-1.5 text-[12px] text-amber-300">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> Gmail never confirmed whether the last send went out.
          The agent checks the Sent folder before anything else goes to this lead.
        </p>
      )}
      {m.review && !m.review.passed && m.review.issues.length > 0 && (
        <div className="mt-2 rounded-lg border border-amber-500/25 bg-amber-500/5 px-3 py-2 text-[12px] text-amber-200">
          <p className="flex items-center gap-1.5 font-semibold"><ShieldAlert size={13} /> Quality review flagged this draft</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {m.review.issues.map((i) => <li key={i}>{i}</li>)}
          </ul>
          <p className="mt-1 text-amber-200/70">In auto mode this would wait for you. Fix it or send it as is: your call.</p>
        </div>
      )}
      {lead && m.touch === 1 && <ResearchNote lead={lead} onChanged={onChanged} />}
      <input className={cn(field, 'mt-3 font-medium')} value={subject} onChange={(e) => setSubject(e.target.value)} />
      <Textarea className="mt-2 text-[13px]" rows={7} value={body} onChange={(e) => setBody(e.target.value)} />
      <p className="mt-1 text-[11px] text-slate-500">The unsubscribe link and postal address footer are added when it sends.</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button onClick={() => act('send')} disabled={!!busy || blocked}
          title={blocked ? 'Fix the blockers above first' : 'Send now (still counts against the daily cap)'}
          className="h-8 gap-1.5 bg-pretzel-pollen text-xs font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
          {busy === 'send' ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />} Approve &amp; send now
        </Button>
        <Button variant="outline" onClick={() => act('approve')} disabled={!!busy} className="h-8 gap-1.5 border-slate-700 text-xs">
          {busy === 'approve' ? <Loader2 size={13} className="animate-spin" /> : <Clock size={13} />} Approve for next send window
        </Button>
        <Button variant="ghost" onClick={() => act('reject')} disabled={!!busy} className="h-8 gap-1.5 text-xs text-slate-400">
          <X size={13} /> Reject
        </Button>
        {error && <span className="text-[12px] text-red-400">{error}</span>}
      </div>
    </div>
  );
}

const pct = (v: number | null) => (v === null ? '—' : `${(v * 100).toFixed(1)}%`);

const HEALTH_LABEL: Record<MailboxHealth['status'], { text: string; cls: string }> = {
  ok: { text: 'Healthy', cls: 'text-emerald-300' },
  warning: { text: 'Watch it: past half the limit, cap held', cls: 'text-amber-300' },
  insufficient_data: { text: 'Not enough sends to judge yet', cls: 'text-slate-400' },
  tripped: { text: 'Sending paused', cls: 'text-red-300' },
};

function MailboxHealthCard({ health, onChanged }: { health: MailboxHealth; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = HEALTH_LABEL[health.status];
  const t = health.thresholds;

  const resume = async () => {
    if (!window.confirm('Resume cold email? Check why it paused first: a bad list keeps bouncing.')) return;
    setBusy(true);
    setError(null);
    try {
      await resetSalesBreaker();
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={cn('rounded-xl border px-4 py-3 text-[12px]',
      health.breaker ? 'border-red-500/30 bg-red-500/5' : 'border-[#2F2A25] bg-[#1A1714]')} data-testid="mailbox-health">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <span className="flex items-center gap-1.5 font-semibold text-slate-200">
          <HeartPulse size={13} /> Mailbox health ({health.windowDays} days)
        </span>
        <span className={label.cls}>{label.text}</span>
        <span className="text-slate-400">{health.sent} sent</span>
        <span className="text-slate-400">Bounces {health.bounces} · {pct(health.bounceRate)} <span className="text-slate-600">(max {pct(t.maxBounceRate)})</span></span>
        <span className="text-slate-400">Opt-outs {health.optOuts} · {pct(health.optOutRate)} <span className="text-slate-600">(max {pct(t.maxOptOutRate)})</span></span>
        <span className="text-slate-400">Replies {pct(health.replyRate)}</span>
      </div>
      {health.breaker && (
        <div className="mt-2 flex flex-wrap items-center gap-3 text-red-200">
          <span className="flex items-start gap-1.5">
            <Ban size={13} className="mt-0.5 shrink-0 text-red-400" />
            Paused {new Date(health.breaker.trippedAt).toLocaleString()} by {health.breaker.by}: {health.breaker.reason}
          </span>
          <Button variant="outline" onClick={resume} disabled={busy} className="h-7 gap-1.5 border-red-500/40 text-xs text-red-100">
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />} Resume sending
          </Button>
          {error && <span className="text-red-400">{error}</span>}
        </div>
      )}
    </div>
  );
}

function OutreachTab({ messages, leads, status, onChanged }: {
  messages: OutreachMessage[] | null; leads: Record<string, LeadRecord>; status: SalesStatus | null; onChanged: () => void;
}) {
  const drafts = (messages ?? []).filter((m) => m.status === 'draft');
  const approved = (messages ?? []).filter((m) => m.status === 'approved' || m.status === 'sending');
  const history = (messages ?? []).filter((m) => ['sent', 'failed'].includes(m.status)).slice(0, 50);
  const blocked = (status?.blockers.length ?? 0) > 0;

  return (
    <div className="space-y-6">
      <section>
        <h2 className="mb-3 text-sm font-semibold text-slate-200">Waiting for you ({drafts.length})</h2>
        {messages && drafts.length === 0 && (
          <p className="rounded-xl border border-dashed border-slate-700 p-8 text-center text-[13px] text-slate-500">
            No drafts. The agent drafts first emails for qualified leads with an email address on its next run,
            or open a lead in Pipeline and hit &quot;Draft email&quot;.
          </p>
        )}
        <div className="grid gap-4 xl:grid-cols-2">
          {drafts.map((m) => <DraftCard key={m.id} m={m} lead={leads[m.leadId]} blocked={blocked} onChanged={onChanged} />)}
        </div>
      </section>

      {approved.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold text-slate-200">Approved, sending in the next window ({approved.length})</h2>
          <ul className="divide-y divide-[#2F2A25] rounded-xl border border-[#2F2A25] bg-[#1A1714]">
            {approved.map((m) => (
              <li key={m.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-[13px]">
                <span className="truncate text-slate-200">{m.to} · {m.subject}</span>
                <span className="shrink-0 text-[11px] text-slate-500">touch {m.touch}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section>
        <h2 className="mb-2 text-sm font-semibold text-slate-200">Sent log</h2>
        <div className="overflow-x-auto rounded-xl border border-[#2F2A25] bg-[#1A1714]">
          <table className="w-full text-left text-[13px]">
            <thead className="text-[11px] uppercase tracking-wider text-slate-500">
              <tr><th className="px-4 py-2.5">To</th><th className="px-4 py-2.5">Subject</th><th className="px-4 py-2.5">Touch</th><th className="px-4 py-2.5">When</th><th className="px-4 py-2.5">Result</th></tr>
            </thead>
            <tbody className="divide-y divide-[#2F2A25]">
              {history.map((m) => {
                const lead = leads[m.leadId];
                return (
                  <tr key={m.id}>
                    <td className="px-4 py-2.5 text-slate-200">{m.to}</td>
                    <td className="max-w-[320px] truncate px-4 py-2.5 text-slate-300">{m.subject}</td>
                    <td className="px-4 py-2.5 text-slate-400">{m.touch}</td>
                    <td className="px-4 py-2.5 text-slate-400">{when(m.sentAt ?? m.createdAt)}</td>
                    <td className="px-4 py-2.5">
                      {m.status === 'failed'
                        ? <span className="text-red-400" title={m.error ?? ''}>Failed</span>
                        : lead?.unsubscribed ? <span className="text-slate-500">Opted out</span>
                        : lead?.repliedAt ? <span className="text-emerald-400">Replied</span>
                        : <span className="text-slate-400">Sent</span>}
                    </td>
                  </tr>
                );
              })}
              {messages && history.length === 0 && (
                <tr><td colSpan={5} className="px-4 py-8 text-center text-[12px] text-slate-500">Nothing sent yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

// ── Pipeline ────────────────────────────────────────────────

function LeadDetail({ lead, onClose, onChanged }: { lead: LeadRecord; onClose: () => void; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [instructions, setInstructions] = useState('');

  const run = async (kind: 'score' | 'draft' | 'delete' | 'suppress', fn: () => Promise<unknown>, done: string) => {
    if (kind === 'delete' && !window.confirm(`Delete ${lead.name}? Open drafts to them are cancelled.`)) return;
    if (kind === 'suppress' && !window.confirm(`Never email ${lead.email} again?`)) return;
    setBusy(kind);
    setNote(null);
    try {
      await fn();
      setNote(done);
      onChanged();
      if (kind === 'delete') onClose();
    } catch (e) {
      setNote((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const row = (k: string, v?: string | null) => v ? (
    <div className="flex justify-between gap-3"><dt className="text-slate-500">{k}</dt><dd className="truncate text-right text-slate-200">{v}</dd></div>
  ) : null;

  return (
    <aside className="rounded-xl border border-pretzel-pollen/30 bg-[#1A1714] p-4" data-testid="lead-detail">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-base font-semibold text-slate-100">{lead.name}</div>
          <div className="text-[12px] text-slate-400">{[lead.role, lead.company].filter(Boolean).join(' · ')}</div>
        </div>
        <button onClick={onClose} className="text-slate-500 hover:text-slate-300" aria-label="Close"><X size={16} /></button>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <span className={cn('text-2xl font-bold', scoreTone(lead.score))}>{lead.score ?? '—'}</span>
        <select className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1 text-[12px] text-slate-200" value={lead.stage}
          onChange={(e) => run('score', () => updateLeadStage(lead.id, e.target.value), 'Stage updated')}>
          {STAGES.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
        </select>
        {lead.unsubscribed && <span className="rounded bg-red-500/10 px-1.5 py-0.5 text-[10px] text-red-300">opted out</span>}
      </div>
      <dl className="mt-3 space-y-1.5 text-[12px]">
        {row('Email', lead.email)}
        {row('Website', lead.website)}
        {row('Location', lead.location)}
        {row('Industry', lead.industry)}
        {row('Source', lead.source)}
        {row('Pain point', lead.painPoint)}
        {row('Last contacted', lead.lastContactedAt ? when(lead.lastContactedAt) : null)}
        {row('Replied', lead.repliedAt ? when(lead.repliedAt) : null)}
        {row('Sequence', lead.sequence ? `touch ${lead.sequence.touch}${lead.sequence.nextAt ? `, next ${when(lead.sequence.nextAt)}` : ''}${lead.sequence.stoppedReason ? ` (stopped: ${lead.sequence.stoppedReason})` : ''}` : null)}
      </dl>
      {lead.lastReply && (
        <div className="mt-3 rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-2.5 text-[12px] text-emerald-100">
          <span className="font-semibold">Their reply:</span> {lead.lastReply}
        </div>
      )}
      {lead.notes && <p className="mt-3 whitespace-pre-wrap text-[12px] text-slate-400">{lead.notes}</p>}

      <Textarea className="mt-3 text-[12px]" rows={2} value={instructions} onChange={(e) => setInstructions(e.target.value)}
        placeholder="Optional guidance for the email (e.g. mention their Houston projects)" />
      <div className="mt-2 flex flex-wrap gap-2">
        <Button variant="outline" disabled={!!busy} className="h-8 gap-1.5 border-slate-700 text-xs"
          onClick={() => run('score', () => scoreLead({ ...lead }), 'Scored')}>
          {busy === 'score' ? <Loader2 size={13} className="animate-spin" /> : <Target size={13} />} Score
        </Button>
        <Button variant="outline" disabled={!!busy || !lead.email || lead.unsubscribed} className="h-8 gap-1.5 border-slate-700 text-xs"
          onClick={() => run('draft', () => draftSalesEmail(lead.id, instructions), 'Draft added to the Outreach queue')}>
          {busy === 'draft' ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />} Draft email
        </Button>
        {lead.email && !lead.unsubscribed && (
          <Button variant="ghost" disabled={!!busy} className="h-8 gap-1.5 text-xs text-slate-400"
            onClick={() => run('suppress', () => suppressEmail(lead.email!), 'Suppressed: they will never be emailed')}>
            <Ban size={13} /> Do not contact
          </Button>
        )}
        <Button variant="ghost" disabled={!!busy} className="h-8 gap-1.5 text-xs text-red-400"
          onClick={() => run('delete', () => deleteLead(lead.id), 'Deleted')}>
          <Trash2 size={13} /> Delete
        </Button>
      </div>
      {note && <p className="mt-2 text-[12px] text-slate-400">{note}</p>}
    </aside>
  );
}

function PipelineTab({ leads, onChanged }: { leads: LeadRecord[] | null; onChanged: () => void }) {
  const [stage, setStage] = useState<LeadStage | 'all'>('all');
  const [q, setQ] = useState('');
  const [openId, setOpenId] = useState<string | null>(null);
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    (leads ?? []).forEach((l) => { c[l.stage] = (c[l.stage] ?? 0) + 1; });
    return c;
  }, [leads]);
  const needle = q.trim().toLowerCase();
  const shown = (leads ?? []).filter((l) => (stage === 'all' || l.stage === stage)
    && (!needle || [l.name, l.company, l.email, l.location].some((v) => v?.toLowerCase().includes(needle))));
  const open = (leads ?? []).find((l) => l.id === openId) ?? null;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-3 gap-2 sm:grid-cols-4 lg:grid-cols-8">
        <button onClick={() => setStage('all')}
          className={cn('rounded-lg border p-2.5 text-left', stage === 'all' ? 'border-pretzel-pollen/60 bg-pretzel-pollen/10' : 'border-[#2F2A25] bg-[#1A1714]')}>
          <div className="text-lg font-semibold text-slate-100">{leads?.length ?? 0}</div>
          <div className="text-[11px] text-slate-500">All</div>
        </button>
        {STAGES.map((s) => (
          <button key={s.key} onClick={() => setStage(s.key)}
            className={cn('rounded-lg border p-2.5 text-left', stage === s.key ? 'border-pretzel-pollen/60 bg-pretzel-pollen/10' : 'border-[#2F2A25] bg-[#1A1714]')}>
            <div className={cn('text-lg font-semibold', s.tone)}>{counts[s.key] ?? 0}</div>
            <div className="text-[11px] text-slate-500">{s.label}</div>
          </button>
        ))}
      </div>

      <div className="relative max-w-sm">
        <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
        <input className={cn(field, 'pl-8')} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, company, email, city" />
      </div>

      <div className={cn('grid gap-4', open && 'lg:grid-cols-[1fr_360px]')}>
        <div className="overflow-x-auto rounded-xl border border-[#2F2A25] bg-[#1A1714]">
          <table className="w-full text-left text-[13px]">
            <thead className="text-[11px] uppercase tracking-wider text-slate-500">
              <tr><th className="px-4 py-2.5">Lead</th><th className="px-4 py-2.5">Score</th><th className="px-4 py-2.5">Stage</th><th className="px-4 py-2.5">Email</th><th className="px-4 py-2.5">Source</th></tr>
            </thead>
            <tbody className="divide-y divide-[#2F2A25]">
              {shown.map((l) => (
                <tr key={l.id} onClick={() => setOpenId(l.id)}
                  className={cn('cursor-pointer hover:bg-white/[0.03]', openId === l.id && 'bg-pretzel-pollen/5')}>
                  <td className="px-4 py-2.5">
                    <div className="font-medium text-slate-100">{l.name}</div>
                    <div className="text-[11px] text-slate-500">{[l.role, l.company, l.location].filter(Boolean).join(' · ')}</div>
                  </td>
                  <td className={cn('px-4 py-2.5 font-semibold', scoreTone(l.score))}>{l.score ?? '—'}</td>
                  <td className="px-4 py-2.5 text-slate-300">{STAGE_LABEL[l.stage] ?? l.stage}</td>
                  <td className="px-4 py-2.5 text-slate-400">{l.unsubscribed ? <span className="text-red-300">opted out</span> : l.email ?? <span className="text-slate-600">none</span>}</td>
                  <td className="px-4 py-2.5 text-[12px] text-slate-500">{l.source ?? '—'}</td>
                </tr>
              ))}
              {leads && shown.length === 0 && (
                <tr><td colSpan={5} className="px-4 py-10 text-center text-[12px] text-slate-500">
                  {leads.length === 0 ? 'No leads yet. Import a list in the Import tab.' : 'No leads match.'}
                </td></tr>
              )}
            </tbody>
          </table>
        </div>
        {open && <LeadDetail key={open.id} lead={open} onClose={() => setOpenId(null)} onChanged={onChanged} />}
      </div>
    </div>
  );
}

// ── Import ──────────────────────────────────────────────────

function ImportTab({ onImported }: { onImported: () => void }) {
  const [csv, setCsv] = useState('');
  const [source, setSource] = useState('');
  const [tags, setTags] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const onFile = async (f?: File | null) => {
    if (!f) return;
    setCsv(await f.text());
    if (!source) setSource(f.name.replace(/\.csv$/i, ''));
  };

  const run = async (kind: 'csv' | 'pretzel') => {
    setBusy(kind);
    setError(null);
    setResult(null);
    try {
      const r = kind === 'csv'
        ? await importLeads({ source: source.trim(), csv, tags: tags.split(',').map((t) => t.trim()).filter(Boolean) })
        : await importPretzelUsers(500);
      setResult(r);
      if (kind === 'csv') setCsv('');
      onImported();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const rows = csv.trim() ? csv.trim().split(/\r?\n/).length - 1 : 0;

  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_340px]">
      <section className="rounded-xl border border-[#2F2A25] bg-[#1A1714] p-5">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-100"><FileUp size={15} /> Import a CSV</h2>
        <p className="mt-1 text-[12px] text-slate-500">
          Header row required. Recognized columns: name (or first/last name), email, company, title/role, website, phone,
          city/state/location, industry, linkedin, notes. Duplicates (same email) are merged; suppressed addresses are skipped.
        </p>
        <div className="mt-4 grid gap-3 md:grid-cols-2">
          <label className="block">
            <span className="text-[12px] text-slate-400">Where this list came from (kept with each lead)</span>
            <input className={field} value={source} onChange={(e) => setSource(e.target.value)} placeholder="Apollo export, NARI member directory…" />
          </label>
          <label className="block">
            <span className="text-[12px] text-slate-400">Tags (comma separated, optional)</span>
            <input className={field} value={tags} onChange={(e) => setTags(e.target.value)} placeholder="texas, remodelers" />
          </label>
        </div>
        <Textarea className="mt-3 font-mono text-[12px]" rows={10} value={csv} onChange={(e) => setCsv(e.target.value)}
          placeholder={'name,email,company,title,city\nDana Ortiz,dana@ortizbuild.com,Ortiz Build,Owner,Austin TX'} />
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <input ref={fileRef} type="file" accept=".csv,text/csv" className="hidden" onChange={(e) => void onFile(e.target.files?.[0])} />
          <Button variant="outline" onClick={() => fileRef.current?.click()} className="h-9 gap-1.5 border-slate-700 text-xs">
            <Upload size={13} /> Choose file
          </Button>
          <Button onClick={() => run('csv')} disabled={!!busy || !csv.trim() || source.trim().length < 2}
            className="h-9 gap-1.5 bg-pretzel-pollen text-xs font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
            {busy === 'csv' ? <Loader2 size={13} className="animate-spin" /> : <Users size={13} />} Import {rows > 0 ? `${rows} rows` : ''}
          </Button>
        </div>
      </section>

      <div className="space-y-4">
        <section className="rounded-xl border border-[#2F2A25] bg-[#1A1714] p-5">
          <h2 className="text-sm font-semibold text-slate-100">Pretzel.io free accounts</h2>
          <p className="mt-1 text-[12px] text-slate-500">
            People who signed up but never paid are the warmest list you have. Imports accounts older than 2 days with no paid plan.
          </p>
          <Button variant="outline" onClick={() => run('pretzel')} disabled={!!busy} className="mt-3 h-9 gap-1.5 border-slate-700 text-xs">
            {busy === 'pretzel' ? <Loader2 size={13} className="animate-spin" /> : <Users size={13} />} Import free users
          </Button>
        </section>
        <section className="rounded-xl border border-amber-500/20 bg-amber-500/5 p-4 text-[12px] text-amber-100/90">
          <p className="font-semibold text-amber-200">Lists that won&apos;t get you in trouble</p>
          <ul className="mt-1.5 list-disc space-y-1 pl-4">
            <li>Business addresses of contractors you could plausibly help (B2B), from a source you can name.</li>
            <li>No scraped personal inboxes, purchased consumer lists, or anyone in the EU/UK/Canada without consent.</li>
            <li>Verify addresses first (bounces over ~3% wreck the sending domain).</li>
          </ul>
        </section>
        {error && <p className="text-[12px] text-red-400">{error}</p>}
        {result && (
          <section className="rounded-xl border border-emerald-500/20 bg-emerald-500/5 p-4 text-[12px] text-emerald-100">
            <p className="flex items-center gap-1.5 font-semibold"><CheckCircle2 size={13} /> {result.added} added · {result.updated} updated · {result.skippedCount} skipped</p>
            {result.skipped.length > 0 && (
              <ul className="mt-2 space-y-0.5 text-slate-400">
                {result.skipped.slice(0, 8).map((s, i) => <li key={i} className="truncate">{s.row}: {s.reason}</li>)}
              </ul>
            )}
          </section>
        )}
      </div>
    </div>
  );
}

// ── Page ────────────────────────────────────────────────────

export default function SalesPipeline() {
  const [tab, setTab] = useState<TabKey>('outreach');
  // Deep link: ?tab=import (the orchestrator's check-in sends "no prospects yet" here).
  useEffect(() => {
    const wanted = new URLSearchParams(window.location.search).get('tab');
    if (wanted === 'outreach' || wanted === 'pipeline' || wanted === 'import') setTab(wanted);
  }, []);
  const [leads, setLeads] = useState<LeadRecord[] | null>(null);
  const [messages, setMessages] = useState<OutreachMessage[] | null>(null);
  const [status, setStatus] = useState<SalesStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [runNote, setRunNote] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [l, m, s] = await Promise.allSettled([fetchLeads(), fetchSalesMessages(), fetchSalesStatus()]);
    if (l.status === 'fulfilled') setLeads(l.value);
    if (m.status === 'fulfilled') setMessages(m.value);
    if (s.status === 'fulfilled') setStatus(s.value);
    const failed = [l, m, s].find((r) => r.status === 'rejected') as PromiseRejectedResult | undefined;
    setError(failed ? (failed.reason as Error).message : null);
  }, []);
  usePolling(load, 60_000);

  const runNow = async () => {
    setRunning(true);
    setRunNote(null);
    try {
      const r = await runSales();
      setRunNote(Object.entries(r).filter(([, v]) => typeof v === 'number').map(([k, v]) => `${k}: ${v}`).join(' · ') || 'Done');
      await load();
    } catch (e) {
      setRunNote((e as Error).message);
    } finally {
      setRunning(false);
    }
  };

  const byId = useMemo(() => Object.fromEntries((leads ?? []).map((l) => [l.id, l])), [leads]);
  const drafts = (messages ?? []).filter((m) => m.status === 'draft').length;

  return (
    <div className="space-y-6 px-4 py-5 md:p-8">
      <div className="flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-xl font-bold tracking-tight text-slate-50 sm:text-2xl">Sales Pipeline</h1>
            <RuntimeBadge />
          </div>
          {status && (
            <p className="mt-1.5 flex flex-wrap items-center gap-x-2 text-[13px] text-slate-400">
              <span><span className="font-medium text-slate-100">{status.leads}</span> leads</span><span>·</span>
              <span><span className="font-medium text-pretzel-pollen">{status.sentToday}/{status.dailyCap}</span> sent today</span><span>·</span>
              <span><span className="font-medium text-slate-100">{status.sentThisMonth}</span> this month</span><span>·</span>
              <span><span className="font-medium text-emerald-400">{status.repliesThisMonth}</span> replies{status.replyRate != null ? ` (${status.replyRate}%)` : ''}</span><span>·</span>
              <span>{status.suppressed} suppressed</span>
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link href="/admin/agents/settings" className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-800 px-3 text-xs text-slate-300 hover:bg-slate-800/50">
            <Settings2 size={13} /> Outreach settings
          </Link>
          <Button onClick={runNow} disabled={running} className="h-9 gap-1.5 bg-pretzel-pollen text-xs font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
            {running ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />} Run outreach now
          </Button>
          <Button variant="outline" onClick={load} className="h-9 w-9 border-slate-800 p-0" aria-label="Refresh"><RefreshCw size={13} /></Button>
        </div>
      </div>

      {runNote && <p className="text-[12px] text-slate-400">Last run: {runNote}</p>}
      {error && !status && (
        <div className="flex items-center gap-2 rounded-lg border border-red-900/60 bg-red-950/20 px-4 py-3 text-[13px] text-red-200">
          <AlertTriangle size={15} className="text-red-400" /> {error}
        </div>
      )}

      {status && (
        <div className={cn('rounded-xl border px-4 py-3 text-[12px]',
          status.enabled && status.blockers.length === 0 ? 'border-emerald-500/20 bg-emerald-500/5 text-emerald-100' : 'border-amber-500/25 bg-amber-500/10 text-amber-100')}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="flex items-center gap-1.5 font-semibold">
              <Mail size={13} />
              {status.enabled ? `Outreach on · ${status.sendMode === 'auto' ? 'auto-sends Claude drafts' : 'every email waits for your approval'}` : 'Outreach is off (drafting and sending paused)'}
            </span>
            <span className="text-slate-400">
              Sender: {status.gmail.account ?? 'Gmail not connected'}{status.gmail.canSend === false ? ' (read-only token)' : ''} ·
              {status.inSendWindow ? ' inside the send window' : ' outside the send window'}
            </span>
          </div>
          {status.blockers.length > 0 && (
            <ul className="mt-2 space-y-0.5">
              {status.blockers.map((b) => <li key={b} className="flex items-start gap-1.5"><AlertTriangle size={12} className="mt-0.5 shrink-0 text-amber-400" /> {b}</li>)}
            </ul>
          )}
        </div>
      )}

      {status?.health && <MailboxHealthCard health={status.health} onChanged={load} />}

      <div className="border-b border-line">
        <div className="no-scrollbar flex gap-1 overflow-x-auto">
          {([
            { key: 'outreach', label: 'Outreach queue', icon: Send, badge: drafts },
            { key: 'pipeline', label: 'Pipeline', icon: Target, badge: 0 },
            { key: 'import', label: 'Import leads', icon: Upload, badge: 0 },
          ] as const).map((t) => (
            <button key={t.key} onClick={() => setTab(t.key)}
              className={cn('flex shrink-0 items-center gap-2 border-b-2 px-4 py-3 text-sm font-medium',
                tab === t.key ? 'border-pretzel-pollen bg-pretzel-pollen/10 text-pretzel-pollen' : 'border-transparent text-slate-500 hover:text-slate-300')}>
              <t.icon size={15} /> {t.label}
              {t.badge > 0 && <span className="rounded-full bg-pretzel-pollen/15 px-1.5 py-0.5 text-[10px] font-semibold text-pretzel-pollen">{t.badge}</span>}
            </button>
          ))}
        </div>
      </div>

      {tab === 'outreach' && <OutreachTab messages={messages} leads={byId} status={status} onChanged={load} />}
      {tab === 'pipeline' && <PipelineTab leads={leads} onChanged={load} />}
      {tab === 'import' && <ImportTab onImported={load} />}
    </div>
  );
}
