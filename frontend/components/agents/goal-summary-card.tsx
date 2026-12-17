'use client';

import { useCallback, useState } from 'react';
import Link from 'next/link';
import { Gauge, ChevronRight } from 'lucide-react';
import { usePolling } from '@/lib/use-polling';
import { fetchOrchestrator, type OrchestratorStatus, type PaceStatus } from '@/lib/api';

const TONE: Partial<Record<PaceStatus, string>> = {
  ahead: 'text-emerald-300', on_track: 'text-emerald-300', achieved: 'text-emerald-200',
  behind: 'text-amber-300', at_risk: 'text-red-300', missed: 'text-red-300',
};
const LABEL: Record<PaceStatus, string> = {
  early: 'too early to call', ahead: 'ahead of pace', on_track: 'on track', behind: 'behind',
  at_risk: 'at risk', achieved: 'achieved', missed: 'missed', unknown: "can't measure",
};

/** One-line monthly goal status for the Agents overview; links to the Orchestrator page. */
export function GoalSummaryCard() {
  const [data, setData] = useState<OrchestratorStatus | null>(null);
  const load = useCallback(async () => {
    try { setData(await fetchOrchestrator()); } catch { setData(null); }
  }, []);
  usePolling(load, 120_000);
  if (!data) return null;

  const { goal, pace, latestPlan } = data;
  const pending = latestPlan?.actions.filter((a) => a.status === 'proposed' || a.status === 'todo').length ?? 0;
  const pct = Math.min(100, Math.max(0, pace?.percentComplete ?? 0));
  const money = pace?.unit === 'usd';
  const n = (v: number | null | undefined) =>
    v == null ? '—' : money ? `$${Math.round(v).toLocaleString()}` : Math.round(v).toLocaleString();

  return (
    <Link href="/admin/agents/orchestrator"
      className="mb-6 flex items-center gap-4 rounded-xl border border-violet-500/25 bg-violet-500/[0.06] px-5 py-4 hover:border-violet-400/50 transition-colors">
      <Gauge className="text-violet-400 shrink-0" size={22} />
      {goal && pace ? (
        <div className="flex-1 min-w-0">
          <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
            <span className="font-semibold text-slate-100">Monthly goal: {n(pace.target)} {pace.label}</span>
            <span className="text-slate-400">· {n(pace.progress)} of {n(pace.goalAmount)}</span>
            <span className={TONE[pace.status] ?? 'text-slate-400'}>· {LABEL[pace.status]}</span>
            {pending > 0 && <span className="text-violet-300">· {pending} action{pending > 1 ? 's' : ''} waiting for you</span>}
          </div>
          <div className="mt-2 h-1.5 rounded-full bg-slate-800 overflow-hidden">
            <div className="h-full bg-violet-500" style={{ width: `${pct}%` }} />
          </div>
        </div>
      ) : (
        <div className="flex-1 text-sm text-slate-300">
          <span className="font-semibold text-slate-100">No monthly goal yet.</span> Set one and the orchestrator paces it daily and steers the social autopilot.
        </div>
      )}
      <ChevronRight size={16} className="text-slate-500 shrink-0" />
    </Link>
  );
}
