import React, { useCallback, useState } from 'react';
import { Radio, AlertCircle, Info, CheckCircle2 } from 'lucide-react';
import { clsx } from 'clsx';
import { apiFetch } from '@/lib/backend';
import { usePolling } from '@/lib/use-polling';

interface FeedEvent {
  id: string;
  time: string;
  type: string;
  message: string;
  severity: 'info' | 'warning' | 'error' | 'success';
}

/** Recent analytics_events from /api/admin/analytics/live (last 30 min). Was a hardcoded list. */
export function LiveFeed() {
  const [events, setEvents] = useState<FeedEvent[] | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch('/api/admin/analytics/live');
      const body = await res.json();
      setEvents(Array.isArray(body.events) ? body.events : []);
      setFailed(!res.ok);
    } catch {
      setFailed(true);
    }
  }, []);
  usePolling(load, 30_000);

  const getIconForEvent = (severity: string) => {
    switch (severity) {
      case 'error': return <AlertCircle size={14} className="text-rose-500" />;
      case 'success': return <CheckCircle2 size={14} className="text-emerald-500" />;
      case 'warning': return <AlertCircle size={14} className="text-amber-500" />;
      default: return <Info size={14} className="text-pretzel-teal-light" />;
    }
  };

  return (
    <div className="bg-surface border border-line rounded-xl p-4 sm:p-5 shadow-card overflow-hidden flex flex-col h-[420px] xl:h-[500px]">
      <h3 className="text-sm font-medium text-slate-300 flex justify-between items-center mb-4">
        <span className="flex items-center gap-2">
          <Radio size={16} className="text-pretzel-teal-light animate-pulse" /> Live Activity Feed
        </span>
        <span className="text-[10px] uppercase font-bold tracking-wider text-emerald-500 bg-emerald-500/10 px-2 py-0.5 rounded">Live</span>
      </h3>

      <div className="flex-1 overflow-y-auto pr-2 space-y-4 relative">
        {events && events.length > 0 && (
          <div className="absolute left-[11px] top-2 bottom-0 w-px bg-slate-800 pointer-events-none"></div>
        )}
        {(events ?? []).map((event) => (
          <div key={event.id} className="relative z-10 flex gap-3 pb-2 last:pb-0">
            <div className="mt-0.5 h-6 w-6 rounded-full bg-surface-raised border border-line-strong flex items-center justify-center z-10">
              {getIconForEvent(event.severity)}
            </div>
            <div>
              <p className={clsx(
                'text-sm font-medium',
                event.severity === 'error' ? 'text-rose-200' :
                event.severity === 'warning' ? 'text-amber-200' : 'text-slate-200'
              )}>
                {event.message}
              </p>
              <span className="text-xs text-slate-500">{event.time} &middot; {String(event.type).toUpperCase()}</span>
            </div>
          </div>
        ))}
        {events === null && !failed && <p className="text-sm text-slate-500">Loading events...</p>}
        {failed && <p className="text-sm text-slate-500">Activity feed unavailable.</p>}
        {!failed && events?.length === 0 && (
          <p className="text-sm text-slate-500">No activity in the last 30 minutes.</p>
        )}
      </div>
    </div>
  );
}
