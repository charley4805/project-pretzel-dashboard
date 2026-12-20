'use client';

/**
 * Social Hub → Publishing tab.
 *
 * The control surface for the marketing loop:
 *   autopilot drafts ─▶ approval queue (edit / approve / reject) ─▶ publisher ─▶ networks
 *   (publisher = LinkedIn direct, Postiz, or dry run; see backend/app/agents/publisher.py)
 *                                                     published links + UTM attribution ◀─┘
 *
 * Everything here reads live backend state; when the backend is down the panel
 * says so instead of rendering sample data.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Bot, CalendarClock, CheckCircle2, ExternalLink, Link2, Loader2, Play, RefreshCw,
  Rocket, Send, ShieldAlert, Trash2, XCircle, Zap,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { SourceTag } from '@/components/agents/runtime-badge';
import {
  approveSocialPost, cancelSocialPost, fetchAgentSettings, fetchAutopilotStatus, fetchPublisherStatus,
  fetchSocialAttribution, fetchSocialPosts, rejectSocialPost, runAutopilot, saveAgentSettings, syncSocialPosts,
  type AttributionRow, type AutopilotStatus, type PublisherStatus, type SocialConfig, type SocialPostRecord,
} from '@/lib/api';

const LIMITS: Record<string, number> = { twitter: 280, linkedin: 3000, instagram: 2200, facebook: 2000 };
const PLATFORM_LABEL: Record<string, string> = { twitter: 'X', linkedin: 'LinkedIn', instagram: 'Instagram', facebook: 'Facebook' };
const URL_RE = /https?:\/\/[^\s<>"')\]]+/g;

/** Mirrors the backend: X counts every link as 23 characters. */
function countedLength(platform: string, text: string) {
  return platform === 'twitter' ? text.replace(URL_RE, 'x'.repeat(23)).length : text.length;
}

const STATUS_STYLE: Record<string, string> = {
  draft: 'bg-slate-700/40 text-slate-300',
  needs_review: 'bg-amber-500/15 text-amber-400',
  scheduled: 'bg-sky-500/15 text-sky-400',
  publishing: 'bg-sky-500/15 text-sky-300',
  published: 'bg-emerald-500/15 text-emerald-400',
  failed: 'bg-red-500/15 text-red-400',
  cancelled: 'bg-slate-700/40 text-slate-500',
  rejected: 'bg-slate-700/40 text-slate-500',
};

function Pill({ children, className }: { children: React.ReactNode; className?: string }) {
  return <span className={cn('text-[10px] font-semibold px-1.5 py-0.5 rounded', className)}>{children}</span>;
}

function fmt(ts?: string | null) {
  if (!ts) return '—';
  const d = new Date(ts);
  return d.toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

// ── Approval card ──────────────────────────────────────────

function DraftCard({ post, onChanged }: { post: SocialPostRecord; onChanged: () => void }) {
  const [variants, setVariants] = useState<Record<string, string>>(post.variants);
  const [when, setWhen] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(post.error ?? null);

  const over = Object.entries(variants).filter(([p, v]) => countedLength(p, v) > (LIMITS[p] ?? Infinity)).map(([p]) => p);

  const act = async (kind: 'slot' | 'now' | 'at' | 'reject') => {
    setBusy(kind);
    setError(null);
    try {
      if (kind === 'reject') await rejectSocialPost(post.id);
      else
        await approveSocialPost(post.id, {
          variants,
          publishNow: kind === 'now',
          scheduledFor: kind === 'at' && when ? new Date(when).toISOString() : undefined,
        });
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-surface p-4 space-y-3">
      <div className="flex items-center gap-2 flex-wrap">
        <Pill className={STATUS_STYLE[post.status]}>{post.status.replace('_', ' ')}</Pill>
        {post.origin === 'autopilot' && <Pill className="bg-violet-500/15 text-violet-400"><Bot size={10} className="inline mr-1" />autopilot</Pill>}
        <Pill className="bg-slate-800 text-slate-400">{post.type}</Pill>
        <SourceTag source={post.source} model={post.model} />
        <span className="ml-auto text-[11px] text-slate-500">{post.id} · {fmt(post.createdAt)}</span>
      </div>
      {post.brief && <p className="text-[12px] text-slate-500 italic">Brief: {post.brief}</p>}
      {(post.hook || (post.groundingPaths && post.groundingPaths.length > 0)) && (
        <p className="text-[11px] text-slate-500">
          {post.hook && <>Opening: <span className="text-slate-400">{post.hook}</span></>}
          {post.hook && post.groundingPaths && post.groundingPaths.length > 0 && ' · '}
          {post.groundingPaths && post.groundingPaths.length > 0 && (
            <>Grounded in <span className="text-slate-400">{post.groundingPaths.join(', ')}</span></>
          )}
        </p>
      )}
      {post.flaggedWords && post.flaggedWords.length > 0 && (
        <p className="text-[12px] text-amber-400 flex items-center gap-1.5">
          <ShieldAlert size={13} /> Prohibited words: {post.flaggedWords.join(', ')} — edit before approving.
        </p>
      )}
      {post.overLimit && post.overLimit.length > 0 && (
        <p className="text-[12px] text-amber-400 flex items-center gap-1.5">
          <ShieldAlert size={13} /> Too long for {post.overLimit.join(', ')}, even after a rewrite — shorten before approving.
        </p>
      )}
      {post.review && !post.review.passed && post.review.issues.length > 0 && (
        <div className="rounded-lg border border-amber-500/25 bg-amber-500/5 px-3 py-2 text-[12px] text-amber-200">
          <p className="flex items-center gap-1.5 font-semibold"><ShieldAlert size={13} /> Quality review held this post</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {post.review.issues.map((i) => <li key={i}>{i}</li>)}
          </ul>
        </div>
      )}
      {post.xLinksRemoved && post.xLinksRemoved.length > 0 && (
        <p className="text-[12px] text-slate-400">
          No links on X: removed {post.xLinksRemoved.join(', ')} from the X version (LinkedIn keeps it).
        </p>
      )}

      {Object.entries(variants).map(([platform, text]) => {
        const n = countedLength(platform, text);
        return (
          <div key={platform}>
            <div className="flex items-center justify-between mb-1">
              <span className="text-[12px] font-medium text-slate-300">{PLATFORM_LABEL[platform] ?? platform}</span>
              <span className={cn('text-[11px]', n > (LIMITS[platform] ?? Infinity) ? 'text-red-400' : 'text-slate-500')}>
                {n}/{LIMITS[platform]}
              </span>
            </div>
            <Textarea
              value={text}
              onChange={(e) => setVariants((v) => ({ ...v, [platform]: e.target.value }))}
              className="text-[13px] min-h-[84px]"
            />
          </div>
        );
      })}

      {post.trackedLinks && post.trackedLinks.length > 0 && (
        <p className="text-[11px] text-slate-500 flex items-center gap-1.5 truncate">
          <Link2 size={12} /> {post.trackedLinks.length} tracked link{post.trackedLinks.length > 1 ? 's' : ''} (UTM: utm_content={post.id})
        </p>
      )}
      {error && <p className="text-[12px] text-red-400">{error}</p>}
      {post.outcomeUnknown && (
        <p className="text-[12px] text-amber-400">
          This may already be live: the network didn&apos;t confirm. Check the page before approving again.
        </p>
      )}

      <div className="flex items-center gap-2 flex-wrap pt-1">
        <Button size="sm" disabled={!!busy || over.length > 0} onClick={() => act('slot')}
          className="bg-pretzel-pollen hover:bg-[#FFD47A] text-[#1C1406] font-semibold h-8 text-xs">
          {busy === 'slot' ? <Loader2 size={13} className="animate-spin mr-1" /> : <CalendarClock size={13} className="mr-1" />}
          Approve · next slot
        </Button>
        <Button size="sm" variant="outline" disabled={!!busy || over.length > 0} onClick={() => act('now')} className="h-8 text-xs">
          {busy === 'now' ? <Loader2 size={13} className="animate-spin mr-1" /> : <Send size={13} className="mr-1" />}
          Publish now
        </Button>
        <Input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} className="h-8 w-full sm:w-[200px] text-xs" />
        <Button size="sm" variant="outline" disabled={!!busy || !when || over.length > 0} onClick={() => act('at')} className="h-8 text-xs">
          Schedule
        </Button>
        <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => act('reject')} className="h-8 text-xs text-slate-400 ml-auto">
          <XCircle size={13} className="mr-1" /> Reject
        </Button>
      </div>
    </div>
  );
}

// ── Autopilot settings ─────────────────────────────────────

function AutopilotSettings({ cfg, onSaved }: { cfg: SocialConfig; onSaved: () => void }) {
  const ap = cfg.autopilot!;
  const [topics, setTopics] = useState(ap.topics.join('\n'));
  const [perWeek, setPerWeek] = useState(ap.postsPerWeek);
  const [hours, setHours] = useState(ap.postingHoursUtc.join(', '));
  const [platforms, setPlatforms] = useState<string[]>(ap.platforms);
  const [landingUrl, setLandingUrl] = useState(cfg.landingUrl ?? '');
  const [state, setState] = useState<{ saving?: boolean; msg?: string; err?: string }>({});

  const save = async () => {
    setState({ saving: true });
    try {
      await saveAgentSettings('social', {
        landingUrl,
        autopilot: {
          ...ap,
          topics: topics.split('\n').map((t) => t.trim()).filter(Boolean),
          postsPerWeek: Number(perWeek),
          postingHoursUtc: hours.split(',').map((h) => Number(h.trim())).filter((h) => Number.isInteger(h)),
          platforms,
        },
      });
      setState({ msg: 'Saved' });
      onSaved();
    } catch (e) {
      setState({ err: (e as Error).message });
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-surface p-4 space-y-3">
      <h3 className="text-sm font-semibold text-slate-200">Autopilot plan</h3>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <label className="text-[12px] text-slate-400 space-y-1">
          <span>Posts per week</span>
          <Input type="number" min={1} max={42} value={perWeek} onChange={(e) => setPerWeek(Number(e.target.value))} className="h-8 text-xs" />
        </label>
        <label className="text-[12px] text-slate-400 space-y-1">
          <span>Posting hours (UTC, comma-separated)</span>
          <Input value={hours} onChange={(e) => setHours(e.target.value)} className="h-8 text-xs" />
        </label>
        <label className="text-[12px] text-slate-400 space-y-1">
          <span>Landing URL (UTM-tagged automatically)</span>
          <Input value={landingUrl} onChange={(e) => setLandingUrl(e.target.value)} className="h-8 text-xs" />
        </label>
      </div>
      <div className="flex gap-2">
        {Object.keys(LIMITS).map((p) => (
          <button key={p} onClick={() => setPlatforms((cur) => (cur.includes(p) ? cur.filter((x) => x !== p) : [...cur, p]))}
            className={cn('px-2.5 py-1 rounded-md text-[11px] font-medium border',
              platforms.includes(p) ? 'border-violet-500 text-violet-300 bg-violet-500/10' : 'border-slate-700 text-slate-500')}>
            {PLATFORM_LABEL[p]}
          </button>
        ))}
      </div>
      <label className="text-[12px] text-slate-400 space-y-1 block">
        <span>Topics (one per line; the agent rotates through them)</span>
        <Textarea value={topics} onChange={(e) => setTopics(e.target.value)} className="text-[12px] min-h-[120px]" />
      </label>
      <div className="flex items-center gap-3">
        <Button size="sm" onClick={save} disabled={state.saving} className="h-8 text-xs bg-pretzel-pollen hover:bg-[#FFD47A] text-[#1C1406] font-semibold">
          {state.saving && <Loader2 size={13} className="animate-spin mr-1" />} Save plan
        </Button>
        {state.msg && <span className="text-[12px] text-emerald-400">{state.msg}</span>}
        {state.err && <span className="text-[12px] text-red-400">{state.err}</span>}
      </div>
    </div>
  );
}

// ── Panel ──────────────────────────────────────────────────

export function PublishingPanel() {
  const [posts, setPosts] = useState<SocialPostRecord[]>([]);
  const [publisher, setPublisher] = useState<PublisherStatus | null>(null);
  const [autopilot, setAutopilot] = useState<AutopilotStatus | null>(null);
  const [cfg, setCfg] = useState<SocialConfig | null>(null);
  const [attribution, setAttribution] = useState<{ connected: boolean; reason?: string; rows: AttributionRow[] } | null>(null);
  const [offline, setOffline] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [p, pub, ap, settings, attr] = await Promise.all([
        fetchSocialPosts(), fetchPublisherStatus(), fetchAutopilotStatus(), fetchAgentSettings(), fetchSocialAttribution(),
      ]);
      setPosts(p);
      setPublisher(pub);
      setAutopilot(ap);
      setCfg(settings.configs.social as SocialConfig);
      setAttribution(attr);
      setOffline(null);
    } catch (e) {
      setOffline((e as Error).message);
    }
  }, []);

  // 60s is plenty: posts change state a few times a day, and hidden tabs don't poll.
  usePolling(load, 60_000);

  const queue = useMemo(() => posts.filter((p) => ['draft', 'needs_review', 'failed'].includes(p.status)), [posts]);
  const pipeline = useMemo(() => posts.filter((p) => ['scheduled', 'publishing', 'published'].includes(p.status)), [posts]);

  const toggle = async (patch: Partial<SocialConfig>) => {
    try {
      await saveAgentSettings('social', patch);
      await load();
    } catch (e) {
      setNotice((e as Error).message);
    }
  };

  const run = async (kind: 'autopilot' | 'sync') => {
    setBusy(kind);
    setNotice(null);
    try {
      if (kind === 'autopilot') {
        const r = await runAutopilot();
        setNotice(r ? `Autopilot: ${r.action}${r.reason ? ` (${r.reason})` : ''}` : null);
      } else {
        const r = await syncSocialPosts();
        setNotice(`Synced from ${publisher?.label ?? 'publisher'}: ${r.changed} update${r.changed === 1 ? '' : 's'}`);
      }
      await load();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (offline) {
    return (
      <div className="rounded-xl border border-red-500/20 bg-red-500/5 p-6 text-sm text-red-300">
        Publishing needs the agent backend: {offline}
      </div>
    );
  }
  if (!publisher || !autopilot || !cfg) {
    return <div className="flex items-center gap-2 text-slate-500 text-sm p-6"><Loader2 size={16} className="animate-spin" /> Loading publishing state…</div>;
  }

  return (
    <div className="space-y-6">
      {/* Status strip */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="rounded-xl border border-slate-800 bg-surface p-4 space-y-2">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-200">
            <Rocket size={15} /> Publishing rail
            <Pill className={publisher.live && publisher.ok !== false ? 'bg-emerald-500/15 text-emerald-400' : 'bg-amber-500/15 text-amber-400'}>
              {publisher.live ? `${publisher.label}${publisher.ok === false ? ' · error' : ' · live'}` : 'Dry run'}
            </Pill>
          </div>
          {publisher.reason && <p className="text-[12px] text-amber-400">{publisher.reason}</p>}
          {publisher.live && (
            <p className="text-[12px] text-slate-400">
              {publisher.provider === 'linkedin'
                ? <>Posting as <span className="text-slate-300">{publisher.author}</span> · other networks are skipped</>
                : <>Connected: {publisher.connectedPlatforms?.length ? publisher.connectedPlatforms.map((p) => PLATFORM_LABEL[p] ?? p).join(', ') : 'none — connect channels in Postiz'}</>}
            </p>
          )}
          <Button size="sm" variant="outline" onClick={() => run('sync')} disabled={busy === 'sync' || !publisher.canSync} className="h-7 text-[11px]">
            {busy === 'sync' ? <Loader2 size={12} className="animate-spin mr-1" /> : <RefreshCw size={12} className="mr-1" />} Sync status
          </Button>
        </div>

        <div className="rounded-xl border border-slate-800 bg-surface p-4 space-y-2">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-200">
            <Bot size={15} /> Marketing autopilot
            <Switch className="ml-auto" checked={!!cfg.autopilot?.enabled}
              onCheckedChange={(v) => toggle({ autopilot: { ...cfg.autopilot!, enabled: v } })} />
          </div>
          <p className="text-[12px] text-slate-400">
            {autopilot.postsThisWeek}/{autopilot.postsPerWeek} posts this week · next slot {fmt(autopilot.nextSlot)}
          </p>
          <p className="text-[12px] text-slate-500">
            Last run: {autopilot.lastResult ? `${autopilot.lastResult.action}${autopilot.lastResult.reason ? ` — ${autopilot.lastResult.reason}` : ''}` : 'never'}
            {!autopilot.loop && ' · in-process loop off (cron-driven)'}
          </p>
          <Button size="sm" variant="outline" onClick={() => run('autopilot')} disabled={busy === 'autopilot'} className="h-7 text-[11px]">
            {busy === 'autopilot' ? <Loader2 size={12} className="animate-spin mr-1" /> : <Play size={12} className="mr-1" />} Draft one now
          </Button>
        </div>

        <div className="rounded-xl border border-slate-800 bg-surface p-4 space-y-2">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-200"><Zap size={15} /> Approval mode</div>
          <div className="flex gap-1 bg-surface border border-slate-800 rounded-lg p-1 w-fit">
            {(['approval', 'auto'] as const).map((m) => (
              <button key={m} onClick={() => toggle({ publishMode: m })}
                className={cn('px-3 py-1 rounded-md text-[11px] font-medium capitalize',
                  cfg.publishMode === m ? 'bg-violet-500/15 text-violet-500' : 'text-slate-500')}>
                {m === 'approval' ? 'Human approves' : 'Auto-schedule'}
              </button>
            ))}
          </div>
          <p className="text-[12px] text-slate-500">
            {cfg.publishMode === 'auto'
              ? 'Clean autopilot posts go straight to the next slot. Flagged or template drafts still wait here.'
              : 'Every post waits for a click below. Recommended until the voice is dialed in.'}
          </p>
        </div>
      </div>

      {notice && <p className="text-[12px] text-slate-300">{notice}</p>}

      {/* Approval queue */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
          <CheckCircle2 size={15} /> Approval queue <Pill className="bg-violet-500/15 text-violet-400">{queue.length}</Pill>
        </h2>
        {queue.length === 0 ? (
          <p className="text-[12px] text-slate-500">Nothing waiting. Use “Draft one now”, or compose with ✨ Generate in New Post.</p>
        ) : (
          queue.map((p) => <DraftCard key={`${p.id}-${p.status}`} post={p} onChanged={load} />)
        )}
      </section>

      {/* Scheduled + published */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2"><CalendarClock size={15} /> Scheduled &amp; published</h2>
        <div className="rounded-xl border border-slate-800 bg-surface divide-y divide-slate-800">
          {pipeline.length === 0 && <p className="text-[12px] text-slate-500 p-4">No posts sent yet.</p>}
          {pipeline.map((p) => (
            <div key={p.id} className="p-3 flex items-start gap-3">
              <Pill className={STATUS_STYLE[p.status]}>{p.status}</Pill>
              {p.dryRun && <Pill className="bg-amber-500/15 text-amber-400">dry run</Pill>}
              <div className="flex-1 min-w-0">
                <p className="text-[13px] text-slate-200 truncate">{Object.values(p.variants)[0]}</p>
                <p className="text-[11px] text-slate-500">
                  {Object.keys(p.externalIds ?? {}).map((k) => PLATFORM_LABEL[k] ?? k).join(', ') || p.platforms.join(', ')}
                  {' · '}{p.status === 'published' ? `published ${fmt(p.publishedAt)}` : `for ${fmt(p.scheduledFor)}`}
                  {p.approvedBy && ` · approved by ${p.approvedBy}`}
                </p>
                {p.skippedPlatforms && Object.keys(p.skippedPlatforms).length > 0 && (
                  <p className="text-[11px] text-amber-400">Skipped: {Object.entries(p.skippedPlatforms).map(([k, v]) => `${k} (${v})`).join('; ')}</p>
                )}
                <div className="flex gap-3 mt-1">
                  {Object.entries(p.releaseUrls ?? {}).map(([k, url]) => (
                    <a key={k} href={url} target="_blank" rel="noreferrer" className="text-[11px] text-sky-400 hover:underline flex items-center gap-1">
                      {PLATFORM_LABEL[k] ?? k} <ExternalLink size={10} />
                    </a>
                  ))}
                </div>
              </div>
              {p.status === 'scheduled' && (
                <Button size="sm" variant="ghost" className="h-7 text-[11px] text-slate-400"
                  onClick={async () => { try { await cancelSocialPost(p.id); } catch (e) { setNotice((e as Error).message); } load(); }}>
                  <Trash2 size={12} className="mr-1" /> Cancel
                </Button>
              )}
            </div>
          ))}
        </div>
      </section>

      {/* Attribution */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2"><Link2 size={15} /> Traffic driven (last 30 days)</h2>
        {!attribution?.connected ? (
          <p className="text-[12px] text-slate-500">Analytics DB not connected here; per-post visits appear once DATABASE_URL is set.</p>
        ) : attribution.rows.length === 0 ? (
          <p className="text-[12px] text-slate-500">No social visits yet. Links in posts carry utm_medium=social&amp;utm_content=&lt;post id&gt;.</p>
        ) : (
          <div className="table-scroll">
          <table className="w-full min-w-[600px] text-[12px]">
            <thead><tr className="text-slate-500 text-left"><th className="py-1">Post</th><th>Network</th><th className="text-right">Visits</th><th className="text-right">Signups</th></tr></thead>
            <tbody>
              {attribution.rows.map((r) => (
                <tr key={`${r.postId}-${r.platform}`} className="border-t border-slate-800 text-slate-300">
                  <td className="py-1.5 truncate max-w-[360px]">{r.preview ?? r.postId}</td>
                  <td>{PLATFORM_LABEL[r.platform] ?? r.platform}</td>
                  <td className="text-right">{r.visits}</td>
                  <td className="text-right">{r.signups}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        )}
      </section>

      {cfg.autopilot && <AutopilotSettings cfg={cfg} onSaved={load} />}
    </div>
  );
}
