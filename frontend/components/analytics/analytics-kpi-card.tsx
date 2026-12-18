import React from 'react';

interface KpiCardProps {
  title: string;
  /** Missing values (API down or field absent) render as an em dash instead of crashing. */
  value: number | null | undefined;
  /** Percent change; null/undefined = no baseline, so no badge. */
  delta?: number | null;
  icon?: React.ReactNode;
  loading?: boolean;
  suffix?: string;
  prefix?: string;
  isDecimal?: boolean;
  /** Flip the green/red logic — use for churn rate where lower is better */
  invertDelta?: boolean;
}

export function AnalyticsKpiCard({
  title,
  value,
  delta,
  icon,
  loading,
  suffix,
  prefix,
  isDecimal,
  invertDelta,
}: KpiCardProps) {
  const hasDelta = typeof delta === 'number' && Number.isFinite(delta);
  const isFlat = hasDelta && delta === 0;
  const isPositive = invertDelta ? (delta ?? 0) < 0 : (delta ?? 0) > 0;
  const deltaClass = isFlat
    ? 'bg-slate-500/10 text-slate-400'
    : isPositive
      ? 'bg-emerald-500/10 text-emerald-400'
      : 'bg-rose-500/10 text-rose-400';
  const arrow = isFlat ? '→' : (delta ?? 0) > 0 ? '↑' : '↓';
  const num = typeof value === 'number' && Number.isFinite(value) ? value : null;
  const displayValue = num === null ? '—' : isDecimal ? num.toFixed(1) : num.toLocaleString();

  return (
    <div className="bg-surface border border-line rounded-xl p-3.5 sm:p-4 shadow-card flex flex-col justify-between min-h-[7.5rem] sm:h-32 hover:border-line-strong group">
      <div className="flex justify-between items-start mb-1">
        <h4 className="text-slate-400 text-xs font-medium leading-snug">{title}</h4>
        <div className="p-1.5 bg-slate-800/50 rounded-md group-hover:bg-slate-800 shrink-0 ml-2">
          {icon}
        </div>
      </div>

      {loading ? (
        <div className="animate-pulse bg-slate-800 h-7 w-24 rounded mt-auto" />
      ) : (
        <div className="flex flex-wrap items-end gap-x-2 gap-y-1 mt-auto">
          <span className="text-xl sm:text-2xl font-semibold tracking-tight text-slate-50 leading-none tabular-nums">
            {num === null ? displayValue : <>{prefix}{displayValue}{suffix}</>}
          </span>
          {hasDelta && (
            <span
              className={`text-xs font-medium px-1.5 py-0.5 rounded mb-0.5 flex items-center gap-0.5 ${deltaClass}`}
              title="vs. previous period"
            >
              {arrow} {Math.abs(delta as number)}%
            </span>
          )}
        </div>
      )}
    </div>
  );
}

