'use client';

/**
 * Orchestrator → Daily check-in.
 *
 * The orchestrator asks every agent what it finished today (counted from what
 * each one actually sent, published or replied to) and writes the stand-up:
 * wins, gaps, and the next move per agent. Runs by itself at the end of the
 * day; "Check in now" runs it for today in this browser's time zone.
 */

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import {
  AlertTriangle, CheckCircle2, CircleDashed, ClipboardCheck, ExternalLink, Loader2, Sparkles, TrendingDown, Trophy, ArrowRight,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import {
  AgentApiError, fetchCheckin, fetchCheckins, runCheckin,
  type Checkin, type CheckinAgentReport, type CheckinOverview,
} from '@/lib/api';

const STATUS = {
  worked: { label: 'Worked', icon: CheckCircle2, tone: 'text-emerald-400', ring: 'border-emerald-500/20' },
  idle: { label: 'Idle', icon: CircleDashed, tone: 'text-slate-400', ring: 'border-slate-800' },
  blocked: { label: 'Blocked', icon: AlertTriangle, tone: 'text-red-400', ring: 'border-red-500/30' },
} as const;

const TONE: Record<string, string> = { amber: 'text-amber-300', red: 'text-red-300' };

function browserZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

function dayLabel(date: string) {
  const d = new Date(`${date}T12:00:00`);
  return d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
}

function AgentCard({ r, move }: { r: CheckinAgentReport; move?: string }) {
  const s = STATUS[r.status];
  const Icon = s.icon;
  return (
    <div className={cn('rounded-lg border bg-slate-950/40 p-4', s.ring)} data-testid={`checkin-${r.agentId}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="text-[13px] font-semibold text-slate-100">{r.name}</span>
        <span className={cn('inline-flex items-center gap-1 text-[11px] font-medium', s.tone)}><Icon size={12} /> {s.label}</span>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1.5">
        {r.done.map((m) => (
          <div key={m.label} className="flex items-baseline justify-between gap-2 text-[12px]">
            <span className="min-w-0 text-slate-400 leading-snug" title={m.label}>{m.label}</span>
            <span className={cn('font-semibold tabular-nums', m.value ? 'text-slate-100' : 'text-slate-600')}>{m.value}</span>
          </div>
        ))}
      </div>
      {r.open.some((m) => m.value) && (
        <div className="mt-3 flex flex-wrap gap-x-3 gap-y-1 border-t border-slate-800 pt-2 text-[11px]">
          {r.open.filter((m) => m.value).map((m) => (
            <span key={m.label} className={cn('text-slate-400', m.tone && TONE[m.tone])}>{m.label}: <b className="tabular-nums">{m.value}</b></span>
          ))}
        </div>
      )}
      {r.blockers.map((b) => (
        <p key={b} className="mt-2 flex items-start gap-1.5 text-[11px] text-red-300/90"><AlertTriangle size={11} className="mt-0.5 shrink-0" /> {b}</p>
      ))}
      {move && (
        <p className="mt-2 flex items-start gap-1.5 text-[12px] text-amber-200"><ArrowRight size={12} className="mt-0.5 shrink-0" /> {move}</p>
      )}
      {(r.fixes?.length ?? 0) > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {r.fixes!.map((f) => {
            const cls = 'inline-flex items-center gap-1 rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[11px] font-medium text-amber-200 hover:bg-amber-500/20';
            return f.external
              ? <a key={f.href} href={f.href} target="_blank" rel="noopener noreferrer" className={cls}>{f.label} <ExternalLink size={10} /></a>
              : <Link key={f.href} href={f.href} className={cls}>{f.label} <ArrowRight size={10} /></Link>;
          })}
        </div>
      )}
    </div>
  );
}

export function DailyCheckin() {
  const [overview, setOverview] = useState<CheckinOverview | null>(null);
  const [shown, setShown] = useState<Checkin | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const o = await fetchCheckins();
      setOverview(o);
      setShown((cur) => (cur && cur.id !== o.latest?.id ? cur : o.latest));
      setError(null);
    } catch (e) {
      setError(e instanceof AgentApiError ? e.message : 'Check-ins unavailable');
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const checkInNow = async () => {
    setRunning(true);
    setError(null);
    try {
      const c = await runCheckin(browserZone());
      setShown(c);
      await load();
      setShown(c);
    } catch (e) {
      setError(e instanceof AgentApiError ? e.message : 'Check-in failed');
    } finally {
      setRunning(false);
    }
  };

  const pick = async (id: string) => {
    if (shown?.id === id) return;
    try {
      setShown(await fetchCheckin(id));
    } catch (e) {
      setError(e instanceof AgentApiError ? e.message : 'Could not load that check-in');
    }
  };

  const moves = Object.fromEntries((shown?.summary.nextMoves ?? []).map((m) => [m.agentId, m.move]));
  const time = shown ? new Date(shown.createdAt).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }) : '';

  return (
    <div className="bg-slate-900/60 border border-slate-800 rounded-xl p-5" data-testid="daily-checkin">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-medium text-slate-300 flex items-center gap-2">
            <ClipboardCheck size={14} className="text-amber-400" /> Daily check-in
          </h3>
          <p className="mt-1 text-[12px] text-slate-500">
            The orchestrator asks every agent what it finished today and what is stuck.
            {overview?.auto && ` Runs by itself at ${String(overview.autoHour).padStart(2, '0')}:00 ${overview.timezone}.`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {overview && overview.history.length > 1 && (
            <select value={shown?.id ?? ''} onChange={(e) => pick(e.target.value)}
              className="h-8 rounded-lg border border-slate-700 bg-slate-900 px-2 text-xs text-slate-300">
              {overview.history.map((h) => (
                <option key={h.id} value={h.id}>{dayLabel(h.date)}{h.auto ? ' · end of day' : ''}</option>
              ))}
            </select>
          )}
          <button onClick={checkInNow} disabled={running}
            className="inline-flex items-center gap-2 rounded-lg bg-pretzel-pollen px-3 py-1.5 text-xs font-semibold text-[#1c1406] hover:opacity-90 disabled:opacity-50">
            {running ? <Loader2 size={13} className="animate-spin" /> : <ClipboardCheck size={13} />}
            {running ? 'Checking in…' : 'Check in now'}
          </button>
        </div>
      </div>

      {error && <p className="mt-3 text-[12px] text-red-400">{error}</p>}
      {!overview && !error && <p className="mt-4 flex items-center gap-2 text-[12px] text-slate-500"><Loader2 size={13} className="animate-spin" /> Loading…</p>}
      {overview && !shown && (
        <p className="mt-4 text-[13px] text-slate-400">No check-in yet today. Press <b>Check in now</b> to ask every agent what it has done.</p>
      )}

      {shown && (
        <div className="mt-4 space-y-4">
          <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-4">
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
              <span>{dayLabel(shown.date)} · {time} · {shown.timezone}</span>
              {shown.source === 'claude'
                ? <span className="inline-flex items-center gap-1 text-emerald-400"><Sparkles size={11} /> Written by Claude</span>
                : <span className="text-amber-400" title={shown.llmError ?? ''}>Counts only (Claude unavailable)</span>}
            </div>
            <p className="mt-2 text-[14px] font-medium text-slate-100">{shown.summary.headline}</p>
            <div className="mt-3 grid gap-4 md:grid-cols-2">
              {shown.summary.wins.length > 0 && (
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-wider text-emerald-400 flex items-center gap-1.5"><Trophy size={11} /> Wins</p>
                  <ul className="mt-1.5 space-y-1 text-[12px] text-slate-300 list-disc pl-4">{shown.summary.wins.map((w) => <li key={w}>{w}</li>)}</ul>
                </div>
              )}
              {shown.summary.gaps.length > 0 && (
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-wider text-red-300 flex items-center gap-1.5"><TrendingDown size={11} /> Gaps</p>
                  <ul className="mt-1.5 space-y-1 text-[12px] text-slate-300 list-disc pl-4">{shown.summary.gaps.map((g) => <li key={g}>{g}</li>)}</ul>
                </div>
              )}
            </div>
          </div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {shown.agents.map((r) => <AgentCard key={r.agentId} r={r} move={moves[r.agentId]} />)}
          </div>
        </div>
      )}
    </div>
  );
}
