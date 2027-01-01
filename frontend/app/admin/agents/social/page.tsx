'use client';

/**
 * Agents → Social Hub.
 *
 *   Publishing  approval queue + autopilot + publisher (components/agents/publishing-panel)
 *   Campaigns   named pushes the agent drafts for; UTM-measured (campaigns-panel)
 *   Engagement  real X mentions and LinkedIn comments, agent-drafted replies, human-sent (engagement-panel)
 *   Calendar    what is scheduled / published, from the post queue
 *   Performance visits and signups per post from UTM attribution
 *
 * Every number on this page is read from the backend. There is no sample data.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { addDays, format, isSameDay, startOfWeek } from 'date-fns';
import {
  AtSign, BarChart3, CalendarDays, ChevronLeft, ChevronRight, Loader2, Megaphone, PenSquare, Rocket, Sparkles,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog';
import {
  fetchCampaigns, fetchEngagement, fetchSocialAttribution, fetchSocialPosts, generateSocialPost,
  type AttributionRow, type CampaignRecord, type SocialPostRecord,
} from '@/lib/api';
import { RuntimeBadge, SourceTag } from '@/components/agents/runtime-badge';
import { PublishingPanel } from '@/components/agents/publishing-panel';
import { CampaignsPanel } from '@/components/agents/campaigns-panel';
import { EngagementPanel } from '@/components/agents/engagement-panel';

type TabKey = 'publishing' | 'campaigns' | 'engagement' | 'calendar' | 'performance';

const TABS: { key: TabKey; label: string; icon: typeof Rocket }[] = [
  { key: 'publishing', label: 'Publishing', icon: Rocket },
  { key: 'campaigns', label: 'Campaigns', icon: Megaphone },
  { key: 'engagement', label: 'Engagement', icon: AtSign },
  { key: 'calendar', label: 'Calendar', icon: CalendarDays },
  { key: 'performance', label: 'Performance', icon: BarChart3 },
];

const PLATFORM_LABEL: Record<string, string> = { twitter: 'X', linkedin: 'LinkedIn', instagram: 'Instagram', facebook: 'Facebook' };
const STATUS_DOT: Record<string, string> = {
  scheduled: 'bg-sky-400', publishing: 'bg-sky-300', published: 'bg-emerald-400', failed: 'bg-red-400',
  draft: 'bg-slate-400', needs_review: 'bg-amber-400',
};

// ── Composer: the brief goes to the social agent; the result joins the approval queue ──

function ComposerModal({ open, onClose, campaigns, onQueued }: {
  open: boolean; onClose: () => void; campaigns: CampaignRecord[]; onQueued: () => void;
}) {
  const [brief, setBrief] = useState('');
  const [platforms, setPlatforms] = useState<string[]>(['linkedin', 'twitter']);
  const [postType, setPostType] = useState('educational');
  const [campaignId, setCampaignId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ source: string; model: string | null } | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await generateSocialPost({ brief, platforms, postType, campaignId: campaignId || undefined });
      setResult({ source: r.source, model: r.model });
      setBrief('');
      onQueued();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) { setResult(null); setError(null); onClose(); } }}>
      <DialogContent className="max-w-[560px]">
        <DialogHeader>
          <DialogTitle>New post</DialogTitle>
          <DialogDescription>
            Describe the post. The social agent writes a version per platform and puts it in the Publishing queue,
            where you edit, approve and schedule it.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4 py-2">
          <div className="flex flex-wrap gap-2">
            {['linkedin', 'twitter'].map((p) => {
              const on = platforms.includes(p);
              return (
                <button key={p} type="button" onClick={() => setPlatforms(on ? platforms.filter((x) => x !== p) : [...platforms, p])}
                  className={cn('rounded-md px-3 py-1.5 text-[12px]', on ? 'bg-pretzel-pollen font-semibold text-[#1C1406]' : 'border border-slate-700 text-slate-400')}>
                  {PLATFORM_LABEL[p]}
                </button>
              );
            })}
            <select value={postType} onChange={(e) => setPostType(e.target.value)}
              className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1.5 text-[12px] text-slate-200">
              <option value="educational">Educational</option>
              <option value="promotional">Promotional</option>
              <option value="engagement">Engagement</option>
              <option value="feature_question">Feature question</option>
            </select>
            <select value={campaignId} onChange={(e) => setCampaignId(e.target.value)}
              className="rounded-md border border-slate-700 bg-slate-950 px-2 py-1.5 text-[12px] text-slate-200">
              <option value="">No campaign</option>
              {campaigns.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
            </select>
          </div>
          <Textarea value={brief} onChange={(e) => setBrief(e.target.value)} rows={5}
            placeholder="e.g. A tip for GCs on getting change orders signed before the work starts. Mention the free trial." />
          <div className="flex items-center justify-between text-[12px]">
            <RuntimeBadge />
            {result && <span className="text-emerald-400">Queued for approval · <SourceTag source={result.source} model={result.model} /></span>}
            {error && <span className="text-red-400">{error}</span>}
          </div>
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>Close</Button>
          <Button onClick={submit} disabled={busy || platforms.length === 0}
            className="gap-1.5 bg-pretzel-pollen font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
            {busy ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />} {brief.trim() ? 'Write from brief' : 'Suggest a post'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ── Calendar: two weeks of scheduled + published posts ──────

function postTime(p: SocialPostRecord): Date | null {
  const iso = p.status === 'published' ? p.publishedAt : p.scheduledFor;
  return iso ? new Date(iso) : null;
}

function CalendarTab({ posts }: { posts: SocialPostRecord[] | null }) {
  const [offset, setOffset] = useState(0);
  const start = addDays(startOfWeek(new Date(), { weekStartsOn: 1 }), offset * 7);
  const days = Array.from({ length: 14 }, (_, i) => addDays(start, i));
  const dated = (posts ?? []).filter((p) => postTime(p) && ['scheduled', 'publishing', 'published', 'failed'].includes(p.status));
  const preview = (p: SocialPostRecord) => Object.values(p.variants)[0] ?? p.brief ?? '';

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-[13px] text-slate-300">{format(days[0], 'MMM d')} – {format(days[13], 'MMM d, yyyy')}</span>
        <div className="flex gap-1">
          <Button variant="outline" onClick={() => setOffset((o) => o - 1)} className="h-8 w-8 border-slate-700 p-0"><ChevronLeft size={14} /></Button>
          <Button variant="outline" onClick={() => setOffset(0)} className="h-8 border-slate-700 px-3 text-xs">Today</Button>
          <Button variant="outline" onClick={() => setOffset((o) => o + 1)} className="h-8 w-8 border-slate-700 p-0"><ChevronRight size={14} /></Button>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {days.map((d) => {
          const items = dated.filter((p) => isSameDay(postTime(p)!, d)).sort((a, b) => +postTime(a)! - +postTime(b)!);
          const today = isSameDay(d, new Date());
          return (
            <div key={d.toISOString()} className={cn('min-h-[110px] rounded-lg border bg-[#1A1714] p-2', today ? 'border-pretzel-pollen/50' : 'border-[#2F2A25]')}>
              <div className={cn('mb-1.5 text-[11px] font-medium', today ? 'text-pretzel-pollen' : 'text-slate-500')}>{format(d, 'EEE d')}</div>
              <div className="space-y-1.5">
                {items.map((p) => (
                  <div key={p.id} className="rounded-md bg-black/20 p-1.5" title={preview(p)}>
                    <div className="flex items-center gap-1 text-[10px] text-slate-400">
                      <span className={cn('h-1.5 w-1.5 rounded-full', STATUS_DOT[p.status] ?? 'bg-slate-500')} />
                      {format(postTime(p)!, 'h:mm a')} · {p.platforms.map((x) => PLATFORM_LABEL[x] ?? x).join(', ')}
                    </div>
                    <p className="mt-0.5 line-clamp-2 text-[11px] text-slate-200">{preview(p)}</p>
                  </div>
                ))}
              </div>
            </div>
          );
        })}
      </div>
      {posts && dated.length === 0 && (
        <p className="text-center text-[12px] text-slate-500">Nothing scheduled or published yet. Approve drafts in Publishing to fill the calendar.</p>
      )}
    </div>
  );
}

// ── Performance: UTM attribution per post ───────────────────

function PerformanceTab({ posts }: { posts: SocialPostRecord[] | null }) {
  const [att, setAtt] = useState<{ connected: boolean; reason?: string; rows: AttributionRow[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    fetchSocialAttribution(30).then(setAtt).catch((e: Error) => setError(e.message));
  }, []);

  const counts = useMemo(() => {
    const out: Record<string, number> = {};
    (posts ?? []).forEach((p) => { out[p.status] = (out[p.status] ?? 0) + 1; });
    return out;
  }, [posts]);
  const byPlatform = useMemo(() => {
    const out: Record<string, number> = {};
    (posts ?? []).filter((p) => p.status === 'published').forEach((p) => p.platforms.forEach((x) => { out[x] = (out[x] ?? 0) + 1; }));
    return out;
  }, [posts]);
  const rows = [...(att?.rows ?? [])].sort((a, b) => b.signups - a.signups || b.visits - a.visits);
  const totals = rows.reduce((t, r) => ({ visits: t.visits + r.visits, signups: t.signups + r.signups }), { visits: 0, signups: 0 });

  const tile = (label: string, v: number | string) => (
    <div className="rounded-xl border border-[#2F2A25] bg-[#1A1714] p-4">
      <div className="text-[12px] text-slate-400">{label}</div>
      <div className="mt-1 text-2xl font-bold text-slate-50">{v}</div>
    </div>
  );

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {tile('Published (all time)', counts.published ?? 0)}
        {tile('Scheduled', (counts.scheduled ?? 0) + (counts.publishing ?? 0))}
        {tile('Visits from social (30d)', att?.connected ? totals.visits.toLocaleString() : '—')}
        {tile('Signups from social (30d)', att?.connected ? totals.signups.toLocaleString() : '—')}
      </div>
      {Object.keys(byPlatform).length > 0 && (
        <p className="text-[12px] text-slate-400">
          Published by platform: {Object.entries(byPlatform).map(([p, n]) => `${PLATFORM_LABEL[p] ?? p} ${n}`).join(' · ')}
        </p>
      )}
      {error && <p className="text-[13px] text-red-400">{error}</p>}
      {att && !att.connected && (
        <p className="rounded-lg border border-amber-500/20 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-200">
          Attribution unavailable: {att.reason ?? 'the analytics database is not reachable'}.
        </p>
      )}
      <div className="overflow-x-auto rounded-xl border border-[#2F2A25] bg-[#1A1714]">
        <table className="w-full text-left text-[13px]">
          <thead className="text-[11px] uppercase tracking-wider text-slate-500">
            <tr><th className="px-4 py-2.5">Post</th><th className="px-4 py-2.5">Platform</th><th className="px-4 py-2.5 text-right">Visits</th><th className="px-4 py-2.5 text-right">Signups</th></tr>
          </thead>
          <tbody className="divide-y divide-[#2F2A25]">
            {rows.map((r) => (
              <tr key={`${r.postId}-${r.platform}`}>
                <td className="max-w-[420px] truncate px-4 py-2.5 text-slate-200">{r.preview ?? r.postId}</td>
                <td className="px-4 py-2.5 text-slate-400">{PLATFORM_LABEL[r.platform] ?? r.platform}</td>
                <td className="px-4 py-2.5 text-right text-slate-200">{r.visits}</td>
                <td className="px-4 py-2.5 text-right font-semibold text-slate-100">{r.signups}</td>
              </tr>
            ))}
            {att?.connected && rows.length === 0 && (
              <tr><td colSpan={4} className="px-4 py-8 text-center text-[12px] text-slate-500">No tracked clicks in the last 30 days yet.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ── Page ────────────────────────────────────────────────────

export default function SocialHub() {
  const [tab, setTab] = useState<TabKey>('publishing');
  const [composerOpen, setComposerOpen] = useState(false);
  const [posts, setPosts] = useState<SocialPostRecord[] | null>(null);
  const [campaigns, setCampaigns] = useState<CampaignRecord[]>([]);
  const [openMentions, setOpenMentions] = useState(0);
  const [queueVersion, setQueueVersion] = useState(0); // remounts the queue after the composer adds a draft

  // Deep links from the overview: /admin/agents/social?tab=engagement
  useEffect(() => {
    const t = new URLSearchParams(window.location.search).get('tab') as TabKey | null;
    if (t && TABS.some((x) => x.key === t)) setTab(t);
  }, []);

  const load = useCallback(async () => {
    const [p, c, e] = await Promise.allSettled([fetchSocialPosts(), fetchCampaigns(), fetchEngagement()]);
    if (p.status === 'fulfilled') setPosts(p.value);
    if (c.status === 'fulfilled') setCampaigns(c.value);
    if (e.status === 'fulfilled') setOpenMentions(e.value.status.open);
  }, []);
  usePolling(load, 60_000);

  const awaiting = (posts ?? []).filter((p) => p.status === 'draft' || p.status === 'needs_review').length;
  const activeCampaigns = campaigns.filter((c) => c.status === 'active').length;
  const badge: Partial<Record<TabKey, number>> = { publishing: awaiting, campaigns: activeCampaigns, engagement: openMentions };

  return (
    <div className="space-y-6 px-4 py-5 md:p-8">
      <div className="flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-slate-50 sm:text-2xl">Social Media Hub</h1>
          <p className="mt-1.5 flex flex-wrap items-center gap-x-2 text-[13px] text-slate-400">
            <span><span className="font-medium text-pretzel-pollen">{awaiting}</span> awaiting approval</span>
            <span>·</span>
            <span><span className="font-medium text-sky-400">{(posts ?? []).filter((p) => p.status === 'scheduled').length}</span> scheduled</span>
            <span>·</span>
            <span><span className="font-medium text-emerald-400">{activeCampaigns}</span> active campaigns</span>
            <span>·</span>
            <span><span className="font-medium text-sky-300">{openMentions}</span> mentions and comments to answer</span>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => setComposerOpen(true)} className="h-9 bg-pretzel-pollen text-sm font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
            <PenSquare size={16} className="mr-1.5" /> New post
          </Button>
          <Button variant="outline" onClick={() => setTab('campaigns')} className="h-9 border-slate-800 text-sm text-slate-300">
            <Megaphone size={16} className="mr-1.5" /> Campaigns
          </Button>
        </div>
      </div>

      <div className="sticky top-14 z-20 -mx-4 border-b border-line bg-canvas/95 px-4 backdrop-blur-md md:top-0 md:mx-0 md:px-0">
        <div className="no-scrollbar flex gap-1 overflow-x-auto">
          {TABS.map((t) => (
            <button key={t.key} onClick={() => setTab(t.key)}
              className={cn('relative flex shrink-0 items-center gap-2 whitespace-nowrap border-b-2 px-3 py-3 text-sm font-medium transition-all sm:px-5',
                tab === t.key ? 'border-pretzel-pollen bg-pretzel-pollen/10 text-pretzel-pollen' : 'border-transparent text-slate-500 hover:bg-slate-800/50 hover:text-slate-300')}>
              <t.icon size={16} /> {t.label}
              {!!badge[t.key] && (
                <span className="rounded-full bg-pretzel-pollen/15 px-1.5 py-0.5 text-[10px] font-semibold text-pretzel-pollen">{badge[t.key]}</span>
              )}
            </button>
          ))}
        </div>
      </div>

      {tab === 'publishing' && <PublishingPanel key={queueVersion} />}
      {tab === 'campaigns' && <CampaignsPanel onChanged={load} />}
      {tab === 'engagement' && <EngagementPanel />}
      {tab === 'calendar' && <CalendarTab posts={posts} />}
      {tab === 'performance' && <PerformanceTab posts={posts} />}

      <ComposerModal open={composerOpen} onClose={() => setComposerOpen(false)} campaigns={campaigns} onQueued={() => { setQueueVersion((v) => v + 1); void load(); }} />
    </div>
  );
}
