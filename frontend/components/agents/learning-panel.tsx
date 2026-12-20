'use client';

/**
 * Orchestrator → What's working.
 *
 * The learning loop's evidence for each experiment (post opening style, autopilot topic, cold-email
 * opening): results per option, a 90% range for its true average, and the chance it's the best.
 * The agents use it to pick the next option (mostly the likely best, always some of the rest).
 * A person can pause an experiment (back to plain rotation), pin one option, change what a post is
 * judged on, or reinstate an email opening the opt-out guardrail suspended.
 */

import { useCallback, useState } from 'react';
import { AlertTriangle, FlaskConical, Loader2, Pause, Pin, PinOff, Play, RefreshCw } from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import {
  fetchLearning, refreshLearning, updateLearning,
  type LearningArm, type LearningExperiment, type LearningObjective, type LearningReport,
} from '@/lib/api';

const card = 'rounded-xl border border-slate-800 bg-slate-900/50 p-5';

const STATUS: Record<LearningExperiment['status'], { text: string; cls: string }> = {
  winner: { text: 'Winner found', cls: 'bg-emerald-500/15 text-emerald-300' },
  leaning: { text: 'Leaning', cls: 'bg-sky-500/15 text-sky-300' },
  exploring: { text: 'Exploring', cls: 'bg-slate-700/60 text-slate-300' },
  no_signal: { text: 'No results yet', cls: 'bg-slate-800 text-slate-400' },
  pinned: { text: 'Pinned', cls: 'bg-violet-500/15 text-violet-300' },
  paused: { text: 'Paused', cls: 'bg-amber-500/15 text-amber-300' },
  off: { text: 'Off', cls: 'bg-slate-800 text-slate-400' },
};

const OBJECTIVE_LABEL: Record<LearningObjective, string> = {
  visits: 'Site visits',
  engagement: 'X engagement',
  positive_reply: 'Positive replies',
};

function value(kind: LearningExperiment['kind'], v: number | null | undefined) {
  if (v === null || v === undefined) return '—';
  return kind === 'rate' ? `${(v * 100).toFixed(1)}%` : v.toFixed(v < 10 ? 1 : 0);
}

/** The 90% range as a bar on a shared scale, with the posterior mean marked. */
function RangeBar({ arm, max, kind }: { arm: LearningArm; max: number; kind: LearningExperiment['kind'] }) {
  if (arm.low === null || arm.high === null || max <= 0) return null;
  const left = (arm.low / max) * 100;
  const width = Math.max(1.5, ((arm.high - arm.low) / max) * 100);
  const mid = (arm.posteriorMean / max) * 100;
  return (
    <div className="relative h-2 w-full rounded bg-slate-800" title={`90% range ${value(kind, arm.low)}–${value(kind, arm.high)}`}>
      <div className="absolute top-0 h-2 rounded bg-sky-500/40" style={{ left: `${left}%`, width: `${width}%` }} />
      <div className="absolute -top-0.5 h-3 w-0.5 bg-sky-300" style={{ left: `${Math.min(99.5, mid)}%` }} />
    </div>
  );
}

function Experiment({ e, onChange, busy }: {
  e: LearningExperiment;
  onChange: (patch: { paused?: boolean; pinned?: string | null; objective?: LearningObjective; reinstate?: string }) => void;
  busy: boolean;
}) {
  const status = STATUS[e.status];
  const max = Math.max(0, ...e.arms.map((a) => a.high ?? 0));
  const arms = [...e.arms].sort((a, b) => b.pBest - a.pBest || b.n - a.n);
  return (
    <div className="rounded-lg border border-slate-800 bg-slate-950/40 p-4" data-testid={`learning-${e.name}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h4 className="text-sm font-semibold text-slate-200">{e.label}</h4>
          <span className={cn('rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide', status.cls)}>{status.text}</span>
        </div>
        <div className="flex items-center gap-2 text-[11px]">
          {e.objectives.length > 1 && (
            <select value={e.objective} disabled={busy}
              onChange={(ev) => onChange({ objective: ev.target.value as LearningObjective })}
              className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-slate-300"
              title="What a post is judged on">
              {e.objectives.map((o) => <option key={o} value={o}>Judge on: {OBJECTIVE_LABEL[o]}</option>)}
            </select>
          )}
          {e.pinned ? (
            <button onClick={() => onChange({ pinned: null })} disabled={busy}
              className="inline-flex items-center gap-1 rounded border border-slate-700 px-1.5 py-0.5 text-slate-300 hover:bg-slate-800">
              <PinOff size={11} /> Unpin
            </button>
          ) : null}
          <button onClick={() => onChange({ paused: !e.paused })} disabled={busy}
            className="inline-flex items-center gap-1 rounded border border-slate-700 px-1.5 py-0.5 text-slate-300 hover:bg-slate-800"
            title={e.paused ? 'Resume learning' : 'Pause: options rotate evenly'}>
            {e.paused ? <><Play size={11} /> Resume</> : <><Pause size={11} /> Pause</>}
          </button>
        </div>
      </div>
      <p className="mt-1 text-[12px] text-slate-400">{e.note}</p>
      <p className="text-[11px] text-slate-500">Judged on {e.objectiveLabel}.</p>

      <div className="mt-3 space-y-1.5">
        <div className="grid grid-cols-[minmax(0,1.6fr)_3.5rem_4rem_minmax(0,1fr)_3.5rem_1.5rem] gap-2 text-[10px] uppercase tracking-wide text-slate-500">
          <span>Option</span><span className="text-right">Results</span><span className="text-right">Average</span>
          <span>90% range</span><span className="text-right">Best?</span><span />
        </div>
        {arms.map((a) => (
          <div key={a.arm}
            className={cn('grid grid-cols-[minmax(0,1.6fr)_3.5rem_4rem_minmax(0,1fr)_3.5rem_1.5rem] items-center gap-2 text-[12px]',
              a.suspended && 'opacity-60')}>
            <span className="truncate text-slate-200" title={a.label}>
              {a.arm}
              {e.pinned === a.arm && <Pin size={10} className="ml-1 inline text-violet-300" />}
              {a.suspended && (
                <span className="ml-1 text-[10px] text-red-300" title={a.suspended.reason}>suspended</span>
              )}
            </span>
            <span className="text-right text-slate-400" title={`${a.pending} waiting for a result`}>
              {a.n}{a.pending ? <span className="text-slate-600"> +{a.pending}</span> : null}
            </span>
            <span className="text-right text-slate-300">{value(e.kind, a.observedMean)}</span>
            <RangeBar arm={a} max={max} kind={e.kind} />
            <span className={cn('text-right', a.pBest >= 0.8 ? 'text-emerald-300' : 'text-slate-400')}>
              {Math.round(a.pBest * 100)}%
            </span>
            <span className="text-right">
              {a.suspended ? (
                <button onClick={() => onChange({ reinstate: a.arm })} disabled={busy} title="Reinstate"
                  className="text-[10px] text-amber-300 hover:text-amber-200">↺</button>
              ) : e.pinned !== a.arm ? (
                <button onClick={() => onChange({ pinned: a.arm })} disabled={busy} title="Use only this option"
                  className="text-slate-600 hover:text-violet-300"><Pin size={11} /></button>
              ) : null}
            </span>
          </div>
        ))}
        {!arms.length && <p className="text-[12px] text-slate-500">No options configured.</p>}
      </div>
    </div>
  );
}

export function LearningPanel() {
  const [data, setData] = useState<LearningReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setData(await fetchLearning());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  usePolling(load, 120_000);

  const run = async (fn: () => Promise<LearningReport>) => {
    setBusy(true);
    try {
      setData(await fn());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={card} data-testid="learning-panel">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="max-w-3xl">
          <h3 className="flex items-center gap-2 text-sm font-medium text-slate-300">
            <FlaskConical size={14} className="text-sky-400" /> What&apos;s working
          </h3>
          <p className="mt-1 text-[12px] text-slate-500">
            Every post and first email records which option it used. Once its result window closes, the result
            counts here, and the agents give more tries to what&apos;s likely best
            {data ? ` (at least ${Math.round(data.explore * 100)}% of tries still go to the others, and each new option gets ${data.warmup} tries first)` : ''}.
            They only choose among options you approved; nothing here changes what gets reviewed or sent.
          </p>
        </div>
        <button onClick={() => run(refreshLearning)} disabled={busy}
          className="inline-flex items-center gap-1 rounded-md border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-50">
          {busy ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />} Collect results
        </button>
      </div>

      {error && <p className="mt-3 text-[12px] text-red-400">{error}</p>}
      {data && !data.enabled && (
        <p className="mt-3 text-[12px] text-amber-300">Learning is off (AGENT_LEARNING=false): every option rotates evenly.</p>
      )}
      {data?.trackingGap && (
        <p className="mt-3 flex items-start gap-1.5 text-[12px] text-amber-300">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> Visits from posts aren&apos;t being recorded: {data.trackingGap}
        </p>
      )}
      {data?.lastRefresh?.errors && data.lastRefresh.errors.length > 0 && !data.trackingGap && (
        <p className="mt-3 text-[11px] text-slate-500">Last collection: {data.lastRefresh.errors.join('; ')}</p>
      )}
      {!!data?.lastRefresh?.unproven && !data.trackingGap && (
        <p className="mt-3 flex items-start gap-1.5 text-[12px] text-amber-300">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" />
          {data.lastRefresh.unproven} post(s) finished their week with no visits, and no social visit has been recorded
          since. They aren&apos;t counted as 0 until tracking shows it still works: check the site still records UTM data.
        </p>
      )}

      <div className="mt-4 grid gap-3 xl:grid-cols-2">
        {data?.experiments.map((e) => (
          <Experiment key={e.name} e={e} busy={busy} onChange={(patch) => run(() => updateLearning(e.name, patch))} />
        ))}
      </div>
      {data && (
        <p className="mt-3 text-[11px] text-slate-500">
          Results collected {data.lastRefreshAt ? new Date(data.lastRefreshAt).toLocaleString() : 'not yet'} (daily).
          Small samples are pulled toward the overall average, so one lucky post can&apos;t crown a winner.
          {!data.persistent && ' Settings here are lost on restart: no state volume is configured.'}
        </p>
      )}
    </div>
  );
}
