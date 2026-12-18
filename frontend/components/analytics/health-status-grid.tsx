import React, { useCallback, useState } from 'react';
import { Activity, ServerCrash, CheckCircle2, CircleSlash } from 'lucide-react';
import { apiFetch } from '@/lib/backend';
import { usePolling } from '@/lib/use-polling';

interface ServiceHealth {
  name: string;
  status: 'healthy' | 'down' | 'not_configured';
  latency_ms: number | null;
  detail?: string;
}

const STATUS_LABEL: Record<ServiceHealth['status'], string> = {
  healthy: 'Healthy',
  down: 'Down',
  not_configured: 'Not connected',
};

/** Live checks from /api/admin/analytics/health. Was a hardcoded "all green" list. */
export function HealthStatusGrid() {
  const [services, setServices] = useState<ServiceHealth[] | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch('/api/admin/analytics/health');
      const body = await res.json();
      setServices(Array.isArray(body.services) ? body.services : []);
      setFailed(!res.ok);
    } catch {
      setFailed(true);
    }
  }, []);
  usePolling(load, 60_000);

  return (
    <div className="bg-surface border border-line rounded-xl p-4 sm:p-5 shadow-card">
      <h3 className="text-sm font-medium text-slate-300 flex items-center gap-2 mb-4">
        <Activity size={16} className="text-emerald-400" /> Platform Health Pulse
      </h3>

      <div className="space-y-3">
        {(services ?? []).map((service) => (
          <div
            key={service.name}
            className="flex items-center justify-between gap-3 p-3 bg-slate-950/60 border border-line rounded-lg hover:bg-surface-raised transition"
            title={service.detail}
          >
            <div className="flex items-center gap-3 min-w-0">
              {service.status === 'healthy' ? (
                <CheckCircle2 size={16} className="text-emerald-500 shrink-0" />
              ) : service.status === 'down' ? (
                <ServerCrash size={16} className="text-rose-500 animate-pulse shrink-0" />
              ) : (
                <CircleSlash size={16} className="text-slate-500 shrink-0" />
              )}
              <div className="min-w-0">
                <p className="text-slate-200 text-sm font-medium">{service.name}</p>
                {service.detail && <p className="text-[11px] text-slate-500 truncate">{service.detail}</p>}
              </div>
            </div>

            <div className="flex items-center gap-3 sm:gap-4 text-xs font-mono shrink-0">
              <span className="hidden xs:inline text-slate-400 w-14 text-right">
                {service.latency_ms !== null ? `${service.latency_ms}ms` : '—'}
              </span>
              <span className={
                service.status === 'healthy' ? 'text-emerald-400' :
                service.status === 'down' ? 'text-rose-400' : 'text-slate-500'
              }>
                {STATUS_LABEL[service.status] ?? service.status}
              </span>
            </div>
          </div>
        ))}
        {services === null && !failed && (
          <div className="p-4 text-center text-sm text-slate-500">Checking health signals...</div>
        )}
        {failed && (
          <div className="p-4 text-center text-sm text-rose-300">Health check failed: the dashboard API didn&apos;t answer.</div>
        )}
      </div>
    </div>
  );
}
