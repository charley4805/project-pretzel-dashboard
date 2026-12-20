'use client';

import { useCallback, useState } from 'react';
import Link from 'next/link';
import {
  Target, Play, Loader2, CheckCircle2, XCircle, AlertTriangle, Settings2, History,
  Sparkles, ListChecks, Gauge, Clock, Pencil, Trash2, WifiOff,
} from 'lucide-react';
import { usePolling } from '@/lib/use-polling';
import {
  fetchOrchestrator, saveGoal, clearGoal, runOrchestrator,
  applyOrchestratorAction, dismissOrchestratorAction, AgentApiError,
  type OrchestratorStatus, type GoalInput, type GoalPace, type PaceStatus,
  type OrchestratorAction, type GoalMetricOption,
} from '@/lib/api';
import { RuntimeBadge } from '@/components/agents/runtime-badge';
import { DailyCheckin } from '@/components/agents/daily-checkin';
import { AutonomyPanel } from '@/components/agents/autonomy-panel';
import { LearningPanel } from '@/components/agents/learning-panel';

// ── Formatting ───────────────────────────────────────────────

const STATUS_STYLE: Record<PaceStatus, { label: string; cls: string }> = {
  early: { label: 'Too early to call', cls: 'bg-slate-500/15 text-slate-300 border-slate-500/30' },
  ahead: { label: 'Ahead of pace', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' },
  on_track: { label: 'On track', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' },
  behind: { label: 'Behind', cls: 'bg-amber-500/15 text-amber-300 border-amber-500/30' },
  at_risk: { label: 'At risk', cls: 'bg-red-500/15 text-red-300 border-red-500/30' },
  achieved: { label: 'Achieved', cls: 'bg-emerald-500/20 text-emerald-200 border-emerald-400/40' },
  missed: { label: 'Missed', cls: 'bg-red-500/15 text-red-300 border-red-500/30' },
  unknown: { label: "Can't measure", cls: 'bg-slate-500/15 text-slate-400 border-slate-500/30' },
};

function fmt(v: number | null | undefined, unit: 'count' | 'usd' = 'count') {
  if (v === null || v === undefined) return '—';
  if (unit === 'usd') return new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 }).format(v);
  return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 1 });
}

function monthLabel(m: string) {
  const [y, mo] = m.split('-').map(Number);
  return new Date(Date.UTC(y, mo - 1, 1)).toLocaleString('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' });
}

function when(iso: string | null | undefined) {
  if (!iso) return 'never';
  const d = new Date(iso);
  return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

const card = 'bg-slate-900/60 border border-slate-800 rounded-xl p-5';
const input = 'w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-pretzel-pollen';

function StatusPill({ status }: { status: PaceStatus }) {
  const s = STATUS_STYLE[status] ?? STATUS_STYLE.unknown;
  return <span className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-medium ${s.cls}`}>{s.label}</span>;
}

// ── Pace card ────────────────────────────────────────────────

function PaceCard({ pace, measureError, onEdit, onClear }: {
  pace: GoalPace; measureError: string | null; onEdit: () => void; onClear: () => void;
}) {
  const pct = Math.min(100, Math.max(0, pace.percentComplete ?? 0));
  const expectedPct = Math.min(100, pace.elapsedFraction * 100);
  const barColor = pace.status === 'at_risk' || pace.status === 'missed' ? 'bg-red-500'
    : pace.status === 'behind' ? 'bg-amber-500' : 'bg-emerald-500';

  return (
    <div className={card}>
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="text-xs uppercase tracking-wider text-slate-500">{monthLabel(pace.month)} goal</div>
          <h2 className="mt-1 text-xl font-semibold text-slate-100">
            {fmt(pace.target, pace.unit)} {pace.label}
          </h2>
          {pace.kind === 'level' && pace.baseline !== undefined && (
            <p className="text-xs text-slate-500 mt-0.5">Growing from {fmt(pace.baseline, pace.unit)} at the start of the goal</p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <StatusPill status={pace.status} />
          <button onClick={onEdit} className="p-1.5 rounded-md text-slate-400 hover:text-slate-100 hover:bg-slate-800" title="Edit goal"><Pencil size={14} /></button>
          <button onClick={onClear} className="p-1.5 rounded-md text-slate-400 hover:text-red-300 hover:bg-slate-800" title="Clear goal"><Trash2 size={14} /></button>
        </div>
      </div>

      {pace.status === 'unknown' ? (
        <div className="mt-5 flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/50 px-4 py-3 text-sm text-slate-400">
          <WifiOff size={14} className="text-red-400/70 shrink-0" />
          {measureError || 'No baseline yet: the source was unreachable when the goal was set. It retries on the next run.'}
        </div>
      ) : (
        <>
          <div className="mt-5 flex items-end gap-2">
            <span className="text-4xl font-bold text-slate-50">{fmt(pace.progress, pace.unit)}</span>
            <span className="pb-1 text-slate-500">of {fmt(pace.goalAmount, pace.unit)}{pace.kind === 'level' ? ' growth' : ''}</span>
          </div>
          <div className="relative mt-3 h-3 rounded-full bg-slate-800 overflow-hidden" aria-label="Progress">
            <div className={`h-full ${barColor} transition-all`} style={{ width: `${pct}%` }} />
            <div className="absolute top-0 h-full w-0.5 bg-slate-200/80" style={{ left: `${expectedPct}%` }} title="Where pace says you should be today" />
          </div>
          <div className="mt-1.5 flex justify-between text-[11px] text-slate-500">
            <span>{pct.toFixed(0)}% done</span>
            <span>│ today's pace mark: {fmt(pace.expected, pace.unit)}</span>
          </div>
          <div className="mt-5 grid grid-cols-1 sm:grid-cols-3 gap-3">
            <Stat label="Projected month end" value={pace.status === 'early' ? 'too early' : fmt(pace.projected, pace.unit)} />
            <Stat label="Needed per day" value={pace.neededPerDay ? fmt(pace.neededPerDay, pace.unit) : '—'} />
            <Stat label="Days left" value={pace.daysLeft.toFixed(0)} />
          </div>
        </>
      )}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg bg-slate-950/50 border border-slate-800 px-3 py-2.5">
      <div className="text-[11px] text-slate-500">{label}</div>
      <div className="text-lg font-semibold text-slate-100">{value}</div>
    </div>
  );
}

// ── Goal form ────────────────────────────────────────────────

const DEFAULT_GOAL: GoalInput = {
  metric: 'signups', target: 50, month: null, autoApply: false, repeat: true,
  minPostsPerWeek: 3, maxPostsPerWeek: 14, runHourUtc: 13, maxDailyEmails: 50, notes: '',
};

function GoalForm({ initial, metrics, onSaved, onCancel }: {
  initial: GoalInput; metrics: GoalMetricOption[]; onSaved: (s: OrchestratorStatus) => void; onCancel?: () => void;
}) {
  const [g, setG] = useState<GoalInput>(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const metric = metrics.find((m) => m.key === g.metric);
  const set = <K extends keyof GoalInput>(k: K, v: GoalInput[K]) => setG((prev) => ({ ...prev, [k]: v }));

  const submit = async () => {
    setSaving(true);
    setError(null);
    try {
      onSaved(await saveGoal({ ...g, month: null }));
    } catch (e) {
      setError(e instanceof AgentApiError ? e.message : 'Could not save the goal');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={card}>
      <h2 className="text-base font-semibold text-slate-100 flex items-center gap-2"><Target size={16} className="text-amber-400" /> Monthly goal</h2>
      <p className="text-sm text-slate-400 mt-1">One number for this month. The orchestrator measures it daily, works out the pace, and adjusts the other agents.</p>

      <div className="mt-5 grid gap-4 md:grid-cols-2">
        <label className="block">
          <span className="text-xs text-slate-400">Metric</span>
          <select className={input} value={g.metric} onChange={(e) => set('metric', e.target.value as GoalInput['metric'])}>
            {metrics.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
          </select>
          {metric && (
            <span className="mt-1 block text-[11px] text-slate-500">
              {metric.source}. {metric.kind === 'level' ? 'Target is the total to reach by month end.' : 'Counted within the month.'}
              {!metric.socialLever && !metric.outreachLever && ' Neither social nor cold email can move this one directly; expect operator tasks.'}
              {metric.outreachLever && ' Cold email outreach is a lever for this metric.'}
            </span>
          )}
        </label>
        <label className="block">
          <span className="text-xs text-slate-400">{metric?.kind === 'level' ? 'Reach by month end' : 'Target this month'}</span>
          <input type="number" min={1} className={input} value={g.target} onChange={(e) => set('target', Number(e.target.value))} />
        </label>
        <label className="block">
          <span className="text-xs text-slate-400">Autopilot posts/week: floor</span>
          <input type="number" min={1} max={42} className={input} value={g.minPostsPerWeek} onChange={(e) => set('minPostsPerWeek', Number(e.target.value))} />
        </label>
        <label className="block">
          <span className="text-xs text-slate-400">Autopilot posts/week: ceiling</span>
          <input type="number" min={1} max={42} className={input} value={g.maxPostsPerWeek} onChange={(e) => set('maxPostsPerWeek', Number(e.target.value))} />
        </label>
        <label className="block">
          <span className="text-xs text-slate-400">Cold email: max sends/day the orchestrator may ramp to</span>
          <input type="number" min={1} max={200} className={input} value={g.maxDailyEmails ?? 50} onChange={(e) => set('maxDailyEmails', Number(e.target.value))} />
        </label>
        <label className="block">
          <span className="text-xs text-slate-400">Daily run (UTC hour)</span>
          <input type="number" min={0} max={23} className={input} value={g.runHourUtc} onChange={(e) => set('runHourUtc', Number(e.target.value))} />
        </label>
        <label className="block">
          <span className="text-xs text-slate-400">Notes for the orchestrator (optional)</span>
          <input className={input} maxLength={1000} placeholder="e.g. focus on GCs in Texas" value={g.notes} onChange={(e) => set('notes', e.target.value)} />
        </label>
      </div>

      <div className="mt-4 space-y-2">
        <label className="flex items-start gap-2 text-sm text-slate-300">
          <input type="checkbox" className="mt-1 accent-[#FFC857]" checked={g.autoApply} onChange={(e) => set('autoApply', e.target.checked)} />
          <span>Let the orchestrator pull its levers automatically
            <span className="block text-[11px] text-slate-500">Cadence, topic order, campaign post drafts and the cold-email ramp, all within your floor, ceiling and email max. Turning engines on and new topics always wait for you; posts and emails still follow their own approval modes.</span>
          </span>
        </label>
        <label className="flex items-start gap-2 text-sm text-slate-300">
          <input type="checkbox" className="mt-1 accent-[#FFC857]" checked={g.repeat} onChange={(e) => set('repeat', e.target.checked)} />
          <span>Carry this goal into next month</span>
        </label>
      </div>

      {error && <p className="mt-3 text-sm text-red-400">{error}</p>}
      <div className="mt-5 flex gap-2">
        <button onClick={submit} disabled={saving || !(g.target > 0)}
          className="inline-flex items-center gap-2 rounded-lg bg-pretzel-pollen hover:bg-[#FFD47A] disabled:opacity-50 px-4 py-2 text-sm font-semibold text-[#1C1406]">
          {saving && <Loader2 size={14} className="animate-spin" />} Save goal
        </button>
        {onCancel && <button onClick={onCancel} className="rounded-lg px-4 py-2 text-sm text-slate-300 hover:bg-slate-800">Cancel</button>}
      </div>
    </div>
  );
}

// ── Plan ─────────────────────────────────────────────────────

const ACTION_LABEL: Record<OrchestratorAction['type'], string> = {
  set_cadence: 'Cadence', reorder_topics: 'Topic order', add_topics: 'New topics',
  enable_autopilot: 'Autopilot', operator_task: 'For you', draft_campaign_posts: 'Campaign posts',
  enable_outreach: 'Cold email', set_outreach_cap: 'Email volume',
};

/** "Did it work?": the goal metric the week before vs the week after the change. Correlation only. */
function FollowUp({ f }: { f: NonNullable<OrchestratorAction['followUp']> }) {
  if (!f.measuredAt) {
    return <p className="text-[11px] text-slate-500 mt-1">Before/after check on {when(f.dueAt)}</p>;
  }
  if (f.before === undefined || f.after === undefined) {
    return <p className="text-[11px] text-slate-500 mt-1">{f.note}</p>;
  }
  const up = f.after > f.before;
  const flat = f.after === f.before;
  return (
    <p className="text-[11px] mt-1 text-slate-400">
      Week before: {fmt(f.before)} · week after:{' '}
      <span className={flat ? 'text-slate-300' : up ? 'text-emerald-300' : 'text-red-300'}>{fmt(f.after)}</span>
      {typeof f.change === 'number' && ` (${f.change > 0 ? '+' : ''}${Math.round(f.change * 100)}%)`}
      <span className="text-slate-600"> · {f.note}</span>
    </p>
  );
}

function ActionRow({ action, onApply, onDismiss, busy }: {
  action: OrchestratorAction; onApply: () => void; onDismiss: () => void; busy: boolean;
}) {
  const open = action.status === 'proposed' || action.status === 'todo' || action.status === 'failed';
  return (
    <div className="flex items-start gap-3 rounded-lg border border-slate-800 bg-slate-950/40 px-4 py-3">
      <span className="mt-0.5 shrink-0 rounded-md bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-300">
        {ACTION_LABEL[action.type]}
      </span>
      <div className="flex-1 min-w-0">
        <p className={`text-sm ${open ? 'text-slate-200' : 'text-slate-500'}`}>{action.description}</p>
        {action.status === 'applied' && (
          <p className="text-[11px] text-emerald-400 mt-1">Applied {when(action.appliedAt)} by {action.appliedBy}</p>
        )}
        {action.followUp && <FollowUp f={action.followUp} />}
        {action.error && <p className="text-[11px] text-red-400 mt-1">{action.error}</p>}
      </div>
      <div className="flex shrink-0 gap-1.5">
        {action.status === 'proposed' || action.status === 'failed' ? (
          <>
            <button onClick={onApply} disabled={busy}
              className="inline-flex items-center gap-1 rounded-md bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 px-2.5 py-1 text-xs font-medium text-white">
              <CheckCircle2 size={12} /> Apply
            </button>
            <button onClick={onDismiss} disabled={busy} className="rounded-md px-2.5 py-1 text-xs text-slate-400 hover:bg-slate-800">Dismiss</button>
          </>
        ) : action.status === 'todo' ? (
          <button onClick={onDismiss} disabled={busy} className="rounded-md border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-800">Mark done</button>
        ) : (
          <span className="text-[11px] text-slate-500 capitalize">{action.status}</span>
        )}
      </div>
    </div>
  );
}

// ── Page ─────────────────────────────────────────────────────

export default function OrchestratorPage() {
  const [data, setData] = useState<OrchestratorStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [running, setRunning] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await fetchOrchestrator());
      setLoadError(null);
    } catch (e) {
      setLoadError(e instanceof AgentApiError ? e.message : 'Orchestrator unavailable');
    }
  }, []);
  usePolling(load, 60_000);

  const runNow = async () => {
    setRunning(true);
    setNotice(null);
    try {
      const r = await runOrchestrator();
      setNotice(r.action === 'planned' ? `New plan: ${r.actions} action(s)` : r.reason ?? r.action);
      await load();
    } catch (e) {
      setNotice(e instanceof AgentApiError ? e.message : 'Run failed');
    } finally {
      setRunning(false);
    }
  };

  const act = async (planId: string, a: OrchestratorAction, kind: 'apply' | 'dismiss') => {
    setBusyAction(a.id);
    setNotice(null);
    try {
      await (kind === 'apply' ? applyOrchestratorAction : dismissOrchestratorAction)(planId, a.id);
      await load();
    } catch (e) {
      setNotice(e instanceof AgentApiError ? e.message : 'Action failed');
      await load();
    } finally {
      setBusyAction(null);
    }
  };

  const onClear = async () => {
    if (!confirm('Clear this month’s goal? The orchestrator stops planning until you set a new one.')) return;
    setData(await clearGoal());
  };

  const plan = data?.latestPlan;
  const goal = data?.goal;

  return (
    <div className="px-4 py-5 md:p-6 lg:p-8 max-w-6xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-50 flex items-center gap-2"><Gauge className="text-amber-400" /> Growth Orchestrator</h1>
          <p className="text-sm text-slate-400 mt-1">Sets the pace for one monthly goal and steers the social autopilot toward it. You stay the approval gate.</p>
        </div>
        <div className="flex items-center gap-2">
          <RuntimeBadge />
          {goal && (
            <button onClick={runNow} disabled={running}
              className="inline-flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900 hover:bg-slate-800 disabled:opacity-50 px-3 py-2 text-sm text-slate-200">
              {running ? <Loader2 size={14} className="animate-spin" /> : <Play size={14} />} Run now
            </button>
          )}
        </div>
      </div>

      {loadError && (
        <div className="flex items-center gap-2 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300">
          <XCircle size={14} /> {loadError}
        </div>
      )}
      {notice && <div className="rounded-lg border border-slate-700 bg-slate-900 px-4 py-2 text-sm text-slate-300">{notice}</div>}
      {data && !data.persistent && (
        <div className="flex items-center gap-2 rounded-lg border border-amber-400/40 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
          <AlertTriangle size={14} /> No volume configured (AGENT_CONFIG_PATH): the goal and plans reset on every deploy.
        </div>
      )}

      {!data && !loadError && <div className="text-slate-500 text-sm flex items-center gap-2"><Loader2 size={14} className="animate-spin" /> Loading…</div>}

      {data && (!goal || editing) && (
        <GoalForm
          initial={goal ? { ...DEFAULT_GOAL, ...goal } : DEFAULT_GOAL}
          metrics={data.metrics}
          onSaved={(s) => { setData(s); setEditing(false); setNotice('Goal saved. Hit Run now for today’s plan, or wait for the daily run.'); }}
          onCancel={goal ? () => setEditing(false) : undefined}
        />
      )}

      {data && goal && data.pace && !editing && (
        <div className="grid gap-6 lg:grid-cols-3">
          <div className="lg:col-span-2">
            <PaceCard pace={data.pace} measureError={data.measureError} onEdit={() => setEditing(true)} onClear={onClear} />
          </div>
          <div className={card}>
            <h3 className="text-sm font-medium text-slate-300 flex items-center gap-2"><Settings2 size={14} className="text-amber-400" /> Levers</h3>
            <dl className="mt-3 space-y-2.5 text-sm">
              <Row k="Social autopilot" v={data.levers.autopilotEnabled ? 'On' : 'Off'} warn={!data.levers.autopilotEnabled} />
              <Row k="Cadence" v={`${data.levers.postsPerWeek}/week (${goal.minPostsPerWeek}–${goal.maxPostsPerWeek})`} />
              <Row k="Publish mode" v={data.levers.publishMode === 'approval' ? 'You approve each post' : 'Auto (clean posts)'} />
              <Row k="Topics in rotation" v={String(data.levers.topics)} />
              <Row k="Active campaigns" v={String(data.levers.activeCampaigns ?? 0)} />
              <Row k="Cold email" v={data.levers.outreach
                ? data.levers.outreach.enabled
                  ? `${data.levers.outreach.sentToday}/${data.levers.outreach.dailyCap} today · ${data.levers.outreach.sendMode === 'auto' ? 'auto-send' : 'you approve'}`
                  : 'Off'
                : '—'} warn={!data.levers.outreach?.enabled || (data.levers.outreach?.blockers?.length ?? 0) > 0} />
              <Row k="Open X mentions" v={String(data.levers.openMentions ?? 0)} />
              <Row k="Changes" v={goal.autoApply ? 'Auto within bounds' : 'Wait for you'} />
              <Row k="Daily run" v={`${String(goal.runHourUtc).padStart(2, '0')}:00 UTC${data.loop ? '' : ' (loop off)'}`} />
              <Row k="Last run" v={when(data.lastRunAt)} />
            </dl>
            <Link href="/admin/agents/settings" className="mt-4 inline-block text-xs text-amber-300 hover:text-amber-200">Agent settings →</Link>
          </div>
        </div>
      )}

      {data && !editing && <AutonomyPanel />}

      {data && !editing && <LearningPanel />}

      {data && !editing && <DailyCheckin />}

      {data && goal && !editing && (
        <div className={`${card} scroll-mt-6`} id="todays-plan">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-medium text-slate-300 flex items-center gap-2"><ListChecks size={14} className="text-amber-400" /> Today’s plan</h3>
            {plan && (
              <span className="text-[11px] text-slate-500 flex items-center gap-1.5">
                <Clock size={11} /> {when(plan.createdAt)} ·
                {plan.source === 'claude'
                  ? <span className="text-emerald-400 flex items-center gap-1"><Sparkles size={11} /> Brief by Claude</span>
                  : <span className="text-amber-400" title={plan.llmError ?? ''}>Template brief{plan.llmError ? ' (Claude unavailable)' : ''}</span>}
              </span>
            )}
          </div>
          {!plan ? (
            <p className="mt-3 text-sm text-slate-500">No plan yet. It runs daily at {String(goal.runHourUtc).padStart(2, '0')}:00 UTC, or hit Run now.</p>
          ) : (
            <>
              <p className="mt-3 text-sm text-slate-200 leading-relaxed">{plan.brief.summary}</p>
              {plan.brief.risks.length > 0 && (
                <ul className="mt-3 space-y-1">
                  {plan.brief.risks.map((r, i) => (
                    <li key={i} className="flex gap-2 text-xs text-amber-300/90"><AlertTriangle size={12} className="mt-0.5 shrink-0" />{r}</li>
                  ))}
                </ul>
              )}
              <div className="mt-4 space-y-2">
                {plan.actions.length === 0 ? (
                  <p className="text-sm text-slate-500">No changes needed today.</p>
                ) : plan.actions.map((a) => (
                  <ActionRow key={a.id} action={a} busy={busyAction === a.id}
                    onApply={() => act(plan.id, a, 'apply')} onDismiss={() => act(plan.id, a, 'dismiss')} />
                ))}
              </div>
              {plan.topics.length > 0 && (
                <div className="mt-5 overflow-x-auto">
                  <h4 className="text-xs uppercase tracking-wider text-slate-500 mb-2">Topic performance (30 days)</h4>
                  <table className="w-full min-w-[420px] text-sm">
                    <thead><tr className="text-left text-[11px] text-slate-500"><th className="font-normal pb-1">Topic</th><th className="font-normal pb-1 text-right">Posts</th><th className="font-normal pb-1 text-right">Visits</th><th className="font-normal pb-1 text-right">Signups</th></tr></thead>
                    <tbody>
                      {plan.topics.map((t) => (
                        <tr key={t.topic} className="border-t border-slate-800">
                          <td className="py-1.5 pr-3 text-slate-300 truncate max-w-md">{t.topic}</td>
                          <td className="py-1.5 text-right text-slate-400">{t.posts}</td>
                          <td className="py-1.5 text-right text-slate-400">{t.visits}</td>
                          <td className="py-1.5 text-right text-slate-200">{t.signups}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {plan.topicsError && <p className="mt-3 text-[11px] text-slate-500">Topic performance: {plan.topicsError}</p>}
            </>
          )}
        </div>
      )}

      {data && (data.history.length > 0 || data.plans.length > 1) && (
        <div className="grid gap-6 lg:grid-cols-2">
          <div className={card}>
            <h3 className="text-sm font-medium text-slate-300 flex items-center gap-2"><History size={14} className="text-amber-400" /> Past months</h3>
            {data.history.length === 0 ? <p className="mt-3 text-sm text-slate-500">The first month closes on the 1st.</p> : (
              <ul className="mt-3 space-y-2">
                {data.history.map((h) => {
                  const m = data.metrics.find((x) => x.key === h.metric);
                  return (
                    <li key={h.month + h.metric} className="flex items-center justify-between text-sm">
                      <span className="text-slate-300">{monthLabel(h.month)} · {m?.label ?? h.metric}</span>
                      <span className="flex items-center gap-2">
                        <span className="text-slate-400">{fmt(h.progress, m?.unit)} / {fmt(h.goalAmount, m?.unit)}</span>
                        <StatusPill status={h.status} />
                      </span>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
          <div className={card}>
            <h3 className="text-sm font-medium text-slate-300 flex items-center gap-2"><Clock size={14} className="text-amber-400" /> Recent runs</h3>
            <ul className="mt-3 space-y-2">
              {data.plans.slice(0, 8).map((p) => (
                <li key={p.id} className="flex items-center justify-between gap-3 text-sm">
                  <span className="text-slate-500 shrink-0">{when(p.createdAt)}</span>
                  <span className="text-slate-400 truncate flex-1">{p.actions} action(s), {p.applied} applied</span>
                  <StatusPill status={p.status} />
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </div>
  );
}

function Row({ k, v, warn }: { k: string; v: string; warn?: boolean }) {
  return (
    <div className="flex justify-between gap-3">
      <dt className="text-slate-500">{k}</dt>
      <dd className={warn ? 'text-amber-300' : 'text-slate-200'}>{v}</dd>
    </div>
  );
}
