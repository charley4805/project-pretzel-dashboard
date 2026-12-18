import React, { useCallback, useState } from 'react';
import { AreaChart, Area, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts';
import { apiFetch } from '@/lib/backend';
import { usePolling } from '@/lib/use-polling';
import { chartAxis, chartGrid, chartTooltip, theme } from '@/lib/theme';

type Load<T> = { kind: 'loading' } | { kind: 'error' } | { kind: 'ok'; rows: T[] };

function useRows<T>(path: string, key: string, pollMs: number): Load<T> {
  const [state, setState] = useState<Load<T>>({ kind: 'loading' });
  const load = useCallback(async () => {
    try {
      const res = await apiFetch(path);
      const body = await res.json();
      if (!res.ok || body.available === false) return setState({ kind: 'error' });
      setState({ kind: 'ok', rows: Array.isArray(body[key]) ? body[key] : [] });
    } catch {
      setState({ kind: 'error' });
    }
  }, [path, key]);
  usePolling(load, pollMs);
  return state;
}

function Empty({ text }: { text: string }) {
  return <div className="h-full flex items-center justify-center text-sm text-slate-500">{text}</div>;
}

const shortDate = (d: string) => d.slice(5); // YYYY-MM-DD → MM-DD
const axis = chartAxis;
const tooltip = chartTooltip;

/** Total users and daily signups over 14 days, from /api/admin/analytics/users (was hardcoded). */
export function GrowthChart() {
  const state = useRows<{ date: string; total: number; new: number }>('/api/admin/analytics/users', 'growth_chart', 300_000);
  if (state.kind === 'loading') return <Empty text="Loading…" />;
  if (state.kind === 'error') return <Empty text="User growth unavailable" />;
  if (!state.rows.length) return <Empty text="No signups in the last 14 days" />;

  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={state.rows} margin={{ top: 10, right: 8, left: -16, bottom: 0 }}>
        <defs>
          <linearGradient id="colorUsers" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor={theme.gold} stopOpacity={0.35} />
            <stop offset="95%" stopColor={theme.gold} stopOpacity={0} />
          </linearGradient>
          <linearGradient id="colorNew" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor={theme.tealLight} stopOpacity={0.35} />
            <stop offset="95%" stopColor={theme.tealLight} stopOpacity={0} />
          </linearGradient>
        </defs>
        <XAxis dataKey="date" tickFormatter={shortDate} {...axis} />
        <YAxis allowDecimals={false} {...axis} />
        <CartesianGrid {...chartGrid} vertical={false} />
        <Tooltip {...tooltip} />
        <Area type="monotone" dataKey="total" name="Total users" stroke={theme.gold} fillOpacity={1} fill="url(#colorUsers)" strokeWidth={2} />
        <Area type="monotone" dataKey="new" name="New signups" stroke={theme.tealLight} fillOpacity={1} fill="url(#colorNew)" strokeWidth={2} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

/** Daily AI requests over 7 days, from /api/admin/analytics/ai (was an empty placeholder). */
export function AiUsageChart() {
  const state = useRows<{ date: string; requests: number; unique_users: number }>('/api/admin/analytics/ai', 'daily_requests', 300_000);
  if (state.kind === 'loading') return <Empty text="Loading…" />;
  if (state.kind === 'error') return <Empty text="AI usage unavailable" />;
  if (!state.rows.length) return <Empty text="No AI requests in the last 7 days" />;

  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={state.rows} margin={{ top: 10, right: 8, left: -16, bottom: 0 }}>
        <XAxis dataKey="date" tickFormatter={shortDate} {...axis} />
        <YAxis allowDecimals={false} {...axis} />
        <CartesianGrid {...chartGrid} vertical={false} />
        <Tooltip {...tooltip} />
        <Bar dataKey="requests" name="Requests" fill={theme.gold} radius={[4, 4, 0, 0]} />
        <Bar dataKey="unique_users" name="Unique users" fill={theme.tealLight} radius={[4, 4, 0, 0]} />
      </BarChart>
    </ResponsiveContainer>
  );
}
