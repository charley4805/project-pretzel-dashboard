'use client';

/**
 * Orchestrator → Autonomy.
 *
 *   Readiness   per channel, how often you send the agent's drafts unedited. A channel earns
 *               auto mode on that record, never on a guess. Engagement (public X replies) never does.
 *   Alerts      what the watchdog sent (webhook / email) and what needs a person right now.
 *   Kill switch every channel back to approval, agent-approved email back to draft, agent-scheduled
 *               posts unscheduled, cold email paused. One click, for when something looks wrong.
 */

import { useCallback, useState } from 'react';
import {
  AlertTriangle, Bell, BellOff, CheckCircle2, CircleDashed, Loader2, OctagonX, Send, ShieldCheck,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import { Button } from '@/components/ui/button';
import {
  fetchAlerts, fetchAutonomyReadiness, pressKillSwitch, testAlert,
  type AlertsOverview, type AutonomyChannel, type AutonomyReadiness, type KillSwitchResult,
} from '@/lib/api';

const CHANNELS: { key: AutonomyChannel; label: string }[] = [
  { key: 'social', label: 'Social posts' },
  { key: 'outreach_first', label: 'First cold emails' },
  { key: 'outreach_followup', label: 'Follow-up emails' },
  { key: 'engagement', label: 'X replies' },
];

const SEVERITY: Record<string, string> = {
  critical: 'text-red-300',
  warning: 'text-amber-300',
  info: 'text-slate-300',
};

const pct = (v: number | null | undefined) => (v === null || v === undefined ? '—' : `${Math.round(v * 100)}%`);

const card = 'rounded-xl border border-slate-800 bg-slate-900/50 p-5';

export function AutonomyPanel() {
  const [readiness, setReadiness] = useState<AutonomyReadiness | null>(null);
  const [alerts, setAlerts] = useState<AlertsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<'kill' | 'test' | null>(null);
  const [killed, setKilled] = useState<KillSwitchResult | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [r, a] = await Promise.all([fetchAutonomyReadiness(), fetchAlerts()]);
      setReadiness(r);
      setAlerts(a);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  usePolling(load, 60_000);

  const kill = async () => {
    if (!window.confirm(
      'Stop all autonomous actions?\n\nSocial and cold email go back to approval, agent-approved emails return to '
      + 'draft, agent-scheduled posts are unscheduled, and cold email pauses until you resume it.',
    )) return;
    setBusy('kill');
    setNote(null);
    try {
      setKilled(await pressKillSwitch());
      await load();
    } catch (e) {
      setNote((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const test = async () => {
    setBusy('test');
    setNote(null);
    try {
      const entry = await testAlert();
      setNote(entry.errors.length ? `Test failed: ${entry.errors.join('; ')}` : `Test sent via ${entry.delivered.join(' and ')}.`);
      await load();
    } catch (e) {
      setNote((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className={card} data-testid="autonomy-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="flex items-center gap-2 text-sm font-medium text-slate-300">
            <ShieldCheck size={14} className="text-amber-400" /> Autonomy
          </h3>
          <p className="mt-1 text-[12px] text-slate-500">
            {readiness
              ? `A channel is ready for auto mode after ${readiness.policy.minDecisions}+ decisions in ${readiness.policy.windowDays} days, `
                + `${pct(readiness.policy.minUnchanged)}+ sent unedited, at most ${pct(readiness.policy.maxRejected)} rejected.`
              : 'Readiness is measured from your approvals, edits and rejections.'}
          </p>
        </div>
        <Button onClick={kill} disabled={busy !== null}
          className="h-8 gap-1.5 bg-red-600 text-xs font-semibold text-white hover:bg-red-500" data-testid="kill-switch">
          {busy === 'kill' ? <Loader2 size={13} className="animate-spin" /> : <OctagonX size={13} />} Kill switch
        </Button>
      </div>

      {error && (
        <p className="mt-3 flex items-center gap-1.5 text-[12px] text-red-300"><AlertTriangle size={12} /> {error}</p>
      )}
      {killed && (
        <p className="mt-3 rounded-lg border border-red-500/30 bg-red-500/5 px-3 py-2 text-[12px] text-red-200">
          Stopped: {killed.emailsReturnedToDraft ?? 0} email(s) back to draft, {killed.postsUnscheduled ?? 0} post(s) unscheduled,
          cold email paused (resume it on the Leads page).
          {killed.errors.length > 0 && ` Could not unschedule: ${killed.errors.join('; ')}`}
        </p>
      )}

      {readiness && (
        <div className="mt-4 grid gap-3 md:grid-cols-2 xl:grid-cols-4">
          {CHANNELS.map(({ key, label }) => {
            const c = readiness.channels[key];
            if (!c) return null;
            const auto = c.mode === 'auto';
            return (
              <div key={key} data-testid={`readiness-${key}`}
                className={cn('rounded-lg border bg-slate-950/40 p-4', c.ready ? 'border-emerald-500/25' : 'border-slate-800')}>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13px] font-semibold text-slate-100">{label}</span>
                  <span className={cn('inline-flex items-center gap-1 text-[11px] font-medium',
                    auto ? 'text-amber-300' : c.ready ? 'text-emerald-300' : 'text-slate-400')}>
                    {c.ready ? <CheckCircle2 size={12} /> : <CircleDashed size={12} />}
                    {auto ? 'Auto' : c.ready ? 'Ready' : 'Approval'}
                  </span>
                </div>
                <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1 text-[12px]">
                  <dt className="text-slate-500">Decisions</dt><dd className="text-right tabular-nums text-slate-200">{c.decisions}</dd>
                  <dt className="text-slate-500">Unedited</dt><dd className="text-right tabular-nums text-slate-200">{pct(c.unchangedRate)}</dd>
                  <dt className="text-slate-500">Rejected</dt><dd className="text-right tabular-nums text-slate-200">{pct(c.rejectedRate)}</dd>
                  <dt className="text-slate-500" title="How often the quality review agreed with you (passed what you sent unedited, held what you changed)">
                    Review agrees
                  </dt>
                  <dd className="text-right tabular-nums text-slate-200">
                    {c.gateAgreement.judged ? `${pct(c.gateAgreement.rate)} of ${c.gateAgreement.judged}` : '—'}
                  </dd>
                </dl>
                <p className="mt-2 text-[11px] text-slate-400">{c.recommendation}</p>
              </div>
            );
          })}
        </div>
      )}

      {alerts && (
        <div className="mt-5 border-t border-slate-800 pt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-[12px] font-semibold text-slate-300">
              {alerts.channels.length ? <Bell size={13} /> : <BellOff size={13} className="text-amber-400" />}
              Alerts {alerts.channels.length
                ? `via ${alerts.channels.join(' and ')}`
                : '· no channel set (ALERT_WEBHOOK_URL or ALERT_EMAIL), so they only show here'}
            </span>
            {alerts.channels.length > 0 && (
              <Button variant="outline" onClick={test} disabled={busy !== null} className="h-7 gap-1.5 border-slate-700 text-xs">
                {busy === 'test' ? <Loader2 size={12} className="animate-spin" /> : <Send size={12} />} Send test
              </Button>
            )}
          </div>
          {note && <p className="mt-2 text-[12px] text-slate-400">{note}</p>}
          {alerts.open.length > 0 && (
            <ul className="mt-3 space-y-1">
              {alerts.open.map((o) => (
                <li key={o.key} className={cn('flex items-start gap-1.5 text-[12px]', SEVERITY[o.severity] ?? 'text-slate-300')}>
                  <AlertTriangle size={12} className="mt-0.5 shrink-0" /> <span><b>{o.title}</b> — {o.detail}</span>
                </li>
              ))}
            </ul>
          )}
          {alerts.open.length === 0 && <p className="mt-2 text-[12px] text-emerald-300/80">Nothing needs you right now.</p>}
          {alerts.recent.length > 0 && (
            <details className="mt-3 text-[12px]">
              <summary className="cursor-pointer text-slate-500 hover:text-slate-300">Recent alerts ({alerts.recent.length})</summary>
              <ul className="mt-2 space-y-1.5">
                {alerts.recent.slice(0, 15).map((a) => (
                  <li key={a.id} className="text-slate-400">
                    <span className="text-slate-500">{new Date(a.at).toLocaleString()}</span>{' '}
                    <span className={SEVERITY[a.severity] ?? ''}>{a.title}</span>
                    {a.errors.length > 0 && <span className="text-red-400"> (delivery failed: {a.errors.join('; ')})</span>}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
