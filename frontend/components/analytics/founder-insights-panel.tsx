import React, { useCallback, useState } from 'react';
import { Sparkles, TrendingUp } from 'lucide-react';
import { apiFetch } from '@/lib/backend';
import { usePolling } from '@/lib/use-polling';

/** Plain-language summary lines from /api/admin/analytics/founder-insights (was hardcoded). */
export function FounderInsightsPanel() {
  const [insights, setInsights] = useState<string[] | null>(null);
  const [failed, setFailed] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await apiFetch('/api/admin/analytics/founder-insights');
      const body = await res.json();
      setInsights(Array.isArray(body.insights) ? body.insights : []);
      setFailed(!res.ok);
    } catch {
      setFailed(true);
    }
  }, []);
  usePolling(load, 120_000);

  return (
    <div className="bg-gradient-to-br from-pretzel-pollen/[0.08] via-surface to-surface border border-pretzel-pollen/20 rounded-xl p-4 sm:p-5 shadow-card relative overflow-hidden">
      <div className="absolute top-0 right-0 p-4 opacity-[0.06] text-pretzel-pollen pointer-events-none">
        <Sparkles size={120} />
      </div>

      <h3 className="text-base font-semibold text-slate-50 flex items-center gap-2 mb-4">
        <Sparkles size={16} className="text-pretzel-pollen" /> Executive Insights
      </h3>

      <ul className="space-y-3 relative z-10">
        {(insights ?? []).map((insight, idx) => (
          <li key={idx} className="flex gap-3 text-sm text-slate-300 items-start">
            <span className="mt-0.5 text-pretzel-pollen">
              <TrendingUp size={14} />
            </span>
            <span className="leading-tight">{insight}</span>
          </li>
        ))}
        {insights === null && !failed && (
          <li className="text-slate-500 text-sm">Analyzing current telemetry...</li>
        )}
        {(failed || insights?.length === 0) && (
          <li className="text-slate-500 text-sm">No insights available: platform metrics couldn&apos;t be read.</li>
        )}
      </ul>
    </div>
  );
}
