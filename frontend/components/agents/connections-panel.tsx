'use client';

/**
 * Settings → Connections.
 *
 * Every row is computed live by GET /api/admin/agents/integrations: which env
 * vars are set on the backend (names only, never values), whether the service
 * answers, and what each connection unlocks for the agents. Nothing here is
 * sample data; a missing key shows as missing.
 */

import { useCallback, useState } from 'react';
import {
  AlertTriangle, CheckCircle2, CircleDashed, ExternalLink, Loader2, RefreshCw, XCircle,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import { fetchConnections, type Connection, type ConnectionStatus, type ConnectionsSummary } from '@/lib/api';

const STATUS: Record<ConnectionStatus, { label: string; icon: typeof CheckCircle2; tone: string; ring: string }> = {
  connected: { label: 'Connected', icon: CheckCircle2, tone: 'text-emerald-400', ring: 'border-emerald-500/25' },
  partial: { label: 'Partly connected', icon: AlertTriangle, tone: 'text-amber-400', ring: 'border-amber-500/30' },
  error: { label: 'Error', icon: XCircle, tone: 'text-red-400', ring: 'border-red-500/30' },
  missing: { label: 'Not connected', icon: CircleDashed, tone: 'text-slate-400', ring: 'border-slate-800' },
};

const CATEGORY_LABEL: Record<Connection['category'], string> = {
  ai: 'AI', email: 'Email', social: 'Social', data: 'Data',
};

const ORDER: ConnectionStatus[] = ['error', 'partial', 'missing', 'connected'];

function ConnectionCard({ c }: { c: Connection }) {
  const s = STATUS[c.status];
  const [open, setOpen] = useState(c.status !== 'connected');
  const Icon = s.icon;
  return (
    <div className={cn('rounded-xl border bg-[#1A1714] p-4', s.ring)} data-testid={`connection-${c.id}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold text-slate-100">{c.name}</span>
            <span className="text-[10px] uppercase tracking-wider text-slate-500">{CATEGORY_LABEL[c.category]}</span>
          </div>
          <p className="mt-1 text-[12px] text-slate-400">{c.detail}</p>
        </div>
        <span className={cn('inline-flex shrink-0 items-center gap-1 text-[11px] font-semibold', s.tone)}>
          <Icon size={13} /> {s.label}
        </span>
      </div>

      {c.unlocks.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {c.unlocks.map((u) => (
            <span key={u} className="text-[10px] px-1.5 py-0.5 rounded bg-slate-800/60 text-slate-300">{u}</span>
          ))}
        </div>
      )}

      <div className="mt-3 flex flex-wrap gap-1.5">
        {c.env.map((e) => (
          <code
            key={e.name}
            title={e.set ? 'Set on the backend service' : 'Not set'}
            className={cn(
              'text-[10px] px-1.5 py-0.5 rounded font-mono',
              e.set ? 'bg-emerald-500/10 text-emerald-300' : 'bg-slate-900 text-slate-500 line-through decoration-slate-600',
            )}
          >
            {e.name}
          </code>
        ))}
      </div>

      {c.setup.length > 0 && (
        <div className="mt-3">
          <button onClick={() => setOpen((v) => !v)} className="text-[11px] font-medium text-pretzel-pollen hover:underline">
            {open ? 'Hide setup steps' : c.status === 'connected' ? 'Show setup notes' : 'How to connect'}
          </button>
          {open && (
            <ol className="mt-2 list-decimal space-y-1 pl-5 text-[12px] text-slate-300">
              {c.setup.map((step, i) => <li key={i}>{step}</li>)}
            </ol>
          )}
        </div>
      )}

      {c.docs && (
        <a href={c.docs} target="_blank" rel="noreferrer" className="mt-3 inline-flex items-center gap-1 text-[11px] text-slate-500 hover:text-slate-300">
          Docs <ExternalLink size={10} />
        </a>
      )}
    </div>
  );
}

export function ConnectionsPanel() {
  const [data, setData] = useState<ConnectionsSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await fetchConnections());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);
  usePolling(load, 120_000);

  if (error && !data) {
    return (
      <div className="rounded-xl border border-red-900/60 bg-red-950/20 p-5 text-[13px] text-red-200 flex items-center justify-between gap-3">
        <span className="flex items-center gap-2"><AlertTriangle size={16} className="text-red-400" /> Couldn&apos;t load connections: {error}</span>
        <button onClick={load} className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-slate-200 border border-slate-700 hover:bg-slate-800">
          <RefreshCw size={12} /> Retry
        </button>
      </div>
    );
  }
  if (!data) {
    return <div className="flex items-center gap-2 text-[13px] text-slate-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Checking connections…</div>;
  }

  const sorted = [...data.connections].sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status));
  const pub = data.publisher;
  return (
    <div className="space-y-5" data-testid="connections-panel">
      <div className="rounded-xl border border-slate-800 bg-[#1A1714] p-4 flex flex-wrap items-center justify-between gap-3">
        <div className="text-[13px] text-slate-300">
          <span className="font-semibold text-slate-100">{data.counts.connected ?? 0}</span> connected ·{' '}
          <span className="font-semibold text-amber-300">{(data.counts.partial ?? 0) + (data.counts.error ?? 0)}</span> need attention ·{' '}
          <span className="font-semibold text-slate-400">{data.counts.missing ?? 0}</span> not connected
          <div className="mt-1 text-[12px] text-slate-500">
            Social publishing rail: <span className="font-mono text-slate-300">{pub.choice ?? 'dryrun (SOCIAL_PUBLISHER unset)'}</span>
            {pub.provider === 'dry-run' && <span className="text-amber-300"> · approved posts are recorded, not posted</span>}
          </div>
        </div>
        <button onClick={load} disabled={loading} className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-slate-200 border border-slate-700 hover:bg-slate-800 disabled:opacity-50">
          <RefreshCw size={12} className={loading ? 'animate-spin' : ''} /> Re-check
        </button>
      </div>
      <p className="text-[12px] text-slate-500">
        Keys live on the backend service in Railway (Variables tab), never in the browser. This page only shows whether each
        variable is set. After changing variables, Railway redeploys and this page reflects it within a minute.
      </p>
      <div className="grid gap-4 lg:grid-cols-2">
        {sorted.map((c) => <ConnectionCard key={c.id} c={c} />)}
      </div>
    </div>
  );
}
