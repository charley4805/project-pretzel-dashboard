'use client';

import React, { useState, useEffect, useCallback } from 'react';
import { AnalyticsKpiCard } from '@/components/analytics/analytics-kpi-card';
import { FounderInsightsPanel } from '@/components/analytics/founder-insights-panel';
import { HealthStatusGrid } from '@/components/analytics/health-status-grid';
import { LiveFeed } from '@/components/analytics/analytics-live-feed';
import { AiUsageChart, GrowthChart } from '@/components/analytics/analytics-growth-chart';
import { fetchAgentsOverview } from '@/lib/api';
import {
  Activity, Users, Search, Brain, Clock,
  Wrench, Star, Building2, CheckCircle, RefreshCw, WifiOff,
} from 'lucide-react';
import { apiFetch } from '@/lib/backend';


function Disconnected({ label = 'Disconnected' }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 rounded-lg border border-line bg-surface/60 px-4 py-3 text-sm text-slate-400">
      <WifiOff size={14} className="text-pretzel-coral/80 shrink-0" />
      {label}
    </div>
  );
}

export default function AnalyticsDashboard() {
  const [overview, setOverview] = useState<any>(null);
  const [knot, setKnot] = useState<any>(null);
  const [agentsOverview, setAgentsOverview] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [agentsLoading, setAgentsLoading] = useState(false);
  const [source, setSource] = useState('all');
  const [range, setRange] = useState('today');

  const fetchData = useCallback(async () => {
    setLoading(true);
    try {
      const [ovRes, knotRes] = await Promise.all([
        apiFetch(`/api/admin/analytics/overview?source_app=${source}`),
        apiFetch(`/api/admin/analytics/knot-metrics`),
      ]);
      const [ovData, knotData] = await Promise.all([ovRes.json(), knotRes.json()]);
      setOverview(ovData);
      setKnot(knotData);
    } catch {
      setOverview(null);
      setKnot(null);
    } finally {
      setLoading(false);
    }
  }, [source]);

  useEffect(() => { fetchData(); }, [fetchData]);

  useEffect(() => {
    const loadAgents = async () => {
      setAgentsLoading(true);
      try {
        const data = await fetchAgentsOverview();
        setAgentsOverview(data);
      } catch {
        setAgentsOverview(null);
      } finally {
        setAgentsLoading(false);
      }
    };
    loadAgents();
  }, []);

  return (
    <div className="min-h-screen text-slate-100 px-4 py-5 md:p-6 font-sans">

      {/* HEADER */}
      <div className="flex flex-col gap-4 lg:flex-row lg:justify-between lg:items-start mb-6">
        <div>
          <h1 className="text-xl sm:text-2xl font-semibold tracking-tight text-slate-50">Ecosystem Analytics</h1>
          <p className="text-slate-400 text-sm mt-0.5">Pretzel.io + PretzelKnot — unified operational overview</p>
        </div>
        <div className="grid grid-cols-2 sm:flex gap-2.5 sm:items-center">
          <select
            value={range}
            onChange={e => setRange(e.target.value)}
            className="select-dark w-full sm:w-auto"
          >
            <option value="today">Today</option>
            <option value="7d">Last 7 Days</option>
            <option value="30d">Last 30 Days</option>
          </select>
          <select
            value={source}
            onChange={e => setSource(e.target.value)}
            className="select-dark w-full sm:w-auto"
          >
            <option value="all">All Ecosystem</option>
            <option value="pretzel">Pretzel.io</option>
            <option value="knot">PretzelKnot</option>
          </select>
          <button
            onClick={fetchData}
            className="btn-primary col-span-2 h-9 text-sm"
          >
            <RefreshCw size={13} /> Refresh
          </button>
        </div>
      </div>

      {/* SOURCE BADGES */}
      <div className="flex flex-wrap gap-2 sm:gap-3 mb-6 sm:mb-8">
        <div className="flex items-center gap-2 bg-surface border border-line rounded-lg px-3 py-1.5">
          <div className="h-2 w-2 rounded-full bg-pretzel-pollen animate-pulse" />
          <span className="text-xs text-slate-400">Pretzel.io — FastAPI + Supabase</span>
        </div>
        <div className="flex items-center gap-2 bg-surface border border-line rounded-lg px-3 py-1.5">
          <div className="h-2 w-2 rounded-full bg-pretzel-teal-light animate-pulse" />
          <span className="text-xs text-slate-400">PretzelKnot — .NET + PostgreSQL</span>
        </div>
      </div>

      <div className="grid grid-cols-12 gap-4 sm:gap-6">
        <div className="col-span-12 xl:col-span-9 space-y-6 sm:space-y-8">

          {/* PRETZEL.IO KPIs */}
          <section>
            <p className="text-[11px] text-pretzel-pollen uppercase tracking-widest font-semibold mb-3 flex items-center gap-1.5">
              🥨 Pretzel.io — Platform
            </p>
            {!overview || overview.available === false ? (
              <Disconnected label="Pretzel.io data unavailable" />
            ) : (
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 sm:gap-4">
                <AnalyticsKpiCard title="Total Users" value={overview.total_users} delta={overview.total_users_delta} icon={<Users size={17} className="text-amber-400" />} loading={loading} />
                <AnalyticsKpiCard title="Active Today (DAU)" value={overview.daily_active} delta={overview.daily_active_delta} icon={<Activity size={17} className="text-emerald-400" />} loading={loading} />
                <AnalyticsKpiCard title="Active Projects" value={overview.active_projects} icon={<Building2 size={17} className="text-pretzel-teal-light" />} loading={loading} />
                <AnalyticsKpiCard title="Contracts (MTD)" value={overview.contracts_this_month} icon={<CheckCircle size={17} className="text-purple-400" />} loading={loading} />
              </div>
            )}
          </section>

          {/* PRETZELKNOT KPIs */}
          <section>
            <p className="text-[11px] text-pretzel-teal-light uppercase tracking-widest font-semibold mb-3">
              🪢 PretzelKnot — Contractor Directory
            </p>
            {!knot || knot.available === false ? (
              <Disconnected label={knot?.reason || 'PretzelKnot data unavailable'} />
            ) : (
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 sm:gap-4">
                <AnalyticsKpiCard title="Total Contractors" value={knot.total_contractors} icon={<Wrench size={17} className="text-pretzel-teal-light" />} loading={loading} />
                <AnalyticsKpiCard title="Verified Profiles" value={knot.verified_contractors} icon={<CheckCircle size={17} className="text-emerald-400" />} loading={loading} />
                <AnalyticsKpiCard title="New Today" value={knot.new_contractors_today} icon={<Users size={17} className="text-amber-400" />} loading={loading} />
                <AnalyticsKpiCard title="Avg Rating" value={knot.avg_rating} icon={<Star size={17} className="text-yellow-400" />} loading={loading} isDecimal />
              </div>
            )}
          </section>

          {/* PLATFORM SIGNALS */}
          <section>
            <p className="text-[11px] text-slate-500 uppercase tracking-widest font-semibold mb-3">Platform Signals</p>
            {!overview || overview.available === false ? (
              <Disconnected label="Platform signals unavailable" />
            ) : (
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 sm:gap-4">
                <AnalyticsKpiCard title="AI Requests" value={overview.ai_requests_today} icon={<Brain size={17} className="text-purple-400" />} loading={loading} />
                <AnalyticsKpiCard title="Search Volume" value={overview.total_searches_today} icon={<Search size={17} className="text-orange-400" />} loading={loading} />
                <AnalyticsKpiCard title="API Requests" value={overview.api_requests_today} icon={<Activity size={17} className="text-slate-400" />} loading={loading} />
                <AnalyticsKpiCard title="Avg Latency" value={overview.avg_api_latency_ms} icon={<Clock size={17} className="text-teal-400" />} loading={loading} suffix="ms" />
              </div>
            )}
          </section>

          <section>
            <p className="text-[11px] text-pretzel-pollen uppercase tracking-widest font-semibold mb-3">Agent Command Summary</p>
            {agentsLoading ? (
              <div className="rounded-xl border border-line bg-surface p-4 text-slate-400">Loading agent summary…</div>
            ) : !agentsOverview ? (
              <Disconnected label="Agent data unavailable" />
            ) : (
              <div className="grid grid-cols-2 xl:grid-cols-4 gap-3 sm:gap-4">
                {[
                  { title: 'Agents', value: agentsOverview.summary.total, color: 'text-slate-100' },
                  { title: 'Online', value: agentsOverview.summary.online, color: 'text-emerald-300' },
                  { title: 'Warnings', value: agentsOverview.summary.warning, color: 'text-amber-300' },
                  { title: 'Errors', value: agentsOverview.summary.error, color: 'text-rose-300' },
                ].map((item) => (
                  <div key={item.title} className="rounded-xl border border-line bg-surface p-4 shadow-card">
                    <p className="text-[11px] uppercase tracking-[0.2em] text-slate-400 mb-2">{item.title}</p>
                    <p className={`text-2xl sm:text-3xl font-semibold tabular-nums ${item.color}`}>{item.value}</p>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* CHARTS */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-6">
            <div className="bg-surface border border-line rounded-xl p-4 sm:p-5 shadow-card">
              <h3 className="text-sm font-medium text-slate-300 mb-4 flex items-center gap-2">
                <Users size={15} className="text-amber-400" /> User Growth & Activation
              </h3>
              <div className="h-64">
                <GrowthChart />
              </div>
            </div>
            <div className="bg-surface border border-line rounded-xl p-4 sm:p-5 shadow-card">
              <h3 className="text-sm font-medium text-slate-300 mb-4 flex items-center gap-2">
                <Brain size={15} className="text-purple-400" /> AI Usage Trends
              </h3>
              <div className="h-64">
                <AiUsageChart />
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 sm:gap-6">
            <HealthStatusGrid />
            <div className="bg-surface border border-line rounded-xl p-4 sm:p-5 shadow-card">
              <h3 className="text-sm font-medium text-slate-300 mb-4 flex items-center gap-2">
                <Clock size={15} /> API Load &amp; Performance
              </h3>
              <div className="h-64 flex items-center justify-center border border-dashed border-line-strong rounded-lg">
                <p className="text-xs text-slate-500 text-center px-6">
                  Not connected yet: needs request counts and latency from the Pretzel.io API.
                </p>
              </div>
            </div>
          </div>
        </div>

        {/* RIGHT SIDEBAR */}
        <div className="col-span-12 xl:col-span-3 space-y-6">
          <FounderInsightsPanel />
          <LiveFeed />
        </div>
      </div>
    </div>
  );
}

