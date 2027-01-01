'use client';

/**
 * Social Hub → Engagement.
 *
 * Real X mentions of the connected account (read with the app bearer token), and comments on
 * our LinkedIn posts (read from LinkedIn's notification emails).
 * The Engagement Agent drafts a reply; a person reads it, edits it and sends it. LinkedIn has no
 * API for this, so there the person pastes the reply and marks it done.
 * Sending is always a human click: X's automation rules forbid unsolicited
 * automated replies, and an account flagged for it loses reach or gets suspended.
 */

import { useCallback, useState } from 'react';
import {
  AlertTriangle, AtSign, CheckCircle2, ExternalLink, Heart, Loader2, MessageCircle, RefreshCw, Send, Sparkles, X,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { SourceTag } from '@/components/agents/runtime-badge';
import {
  dismissEngagement, draftEngagementReply, fetchEngagement, sendEngagementReply, syncEngagement,
  type EngagementItem, type EngagementStatus,
} from '@/lib/api';

function ago(iso: string | null) {
  if (!iso) return '';
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 3600) return `${Math.max(1, Math.round(s / 60))}m`;
  if (s < 86400) return `${Math.round(s / 3600)}h`;
  return `${Math.round(s / 86400)}d`;
}

function MentionCard({ item, canReply, onChanged }: { item: EngagementItem; canReply: boolean; onChanged: (i: EngagementItem) => void }) {
  const [text, setText] = useState(item.draft ?? '');
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(item.error ?? null);
  const linkedin = item.platform === 'linkedin';
  const limit = linkedin ? 1250 : 280;
  const done = item.status === 'replied' || item.status === 'dismissed';

  // A redraft made elsewhere replaces an untouched box, so the warning below matches what Send posts.
  const [seenDraft, setSeenDraft] = useState(item.draft);
  if (item.draft !== seenDraft) {
    setSeenDraft(item.draft);
    if (text === (seenDraft ?? '')) setText(item.draft ?? '');
  }

  const run = async (kind: 'draft' | 'send' | 'dismiss') => {
    setBusy(kind);
    setError(null);
    try {
      const next = kind === 'draft' ? await draftEngagementReply(item.id, text.trim() && text !== item.draft ? text : undefined)
        : kind === 'send' ? await sendEngagementReply(item.id, text)
        : await dismissEngagement(item.id);
      if (kind === 'draft') setText(next.draft ?? '');
      onChanged(next);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className={cn('rounded-xl border bg-[#1A1714] p-4', done ? 'border-[#2F2A25] opacity-70' : 'border-sky-500/20')}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2 text-[13px]">
            <span className="font-semibold text-slate-100">{item.userName}</span>
            <span className="text-slate-500">{linkedin ? 'LinkedIn' : item.userHandle}</span>
            <span className="text-[11px] text-slate-600">{ago(item.createdAt)}</span>
            {item.intent && <span className="rounded bg-slate-800/70 px-1.5 py-0.5 text-[10px] text-slate-300">{item.intent}</span>}
            {item.worthReplying === false && <span className="rounded bg-slate-800/70 px-1.5 py-0.5 text-[10px] text-slate-400">agent: skip</span>}
          </div>
          <p className="mt-1.5 whitespace-pre-wrap text-[13px] text-slate-200">
            {item.content || <em className="text-slate-400">LinkedIn&apos;s email didn&apos;t include the comment. Open it on LinkedIn, then paste it from the Slack card to get a draft.</em>}
          </p>
          <div className="mt-1.5 flex items-center gap-3 text-[11px] text-slate-500">
            {!linkedin && <span className="flex items-center gap-1"><Heart size={11} /> {item.likes}</span>}
            {!linkedin && <span className="flex items-center gap-1"><MessageCircle size={11} /> {item.replies}</span>}
            <a href={item.url} target="_blank" rel="noreferrer" className="flex items-center gap-1 hover:text-slate-300">Open on {linkedin ? 'LinkedIn' : 'X'} <ExternalLink size={10} /></a>
          </div>
        </div>
        {!done && (
          <button onClick={() => run('dismiss')} disabled={!!busy} title="Dismiss" className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-slate-500 hover:bg-slate-800">
            <X size={14} />
          </button>
        )}
      </div>

      {item.status === 'skipped' && (
        <p className="mt-3 text-[12px] text-slate-400">
          Claude judged this spam, so it left the open queue. Add instructions and draft a reply if it was wrong.
        </p>
      )}

      {item.status === 'replied' && item.reply && (
        <div className="mt-3 rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-3 text-[12px] text-emerald-200">
          <span className="flex items-center gap-1 font-semibold"><CheckCircle2 size={12} /> Replied by {item.reply.by}</span>
          <p className="mt-1 whitespace-pre-wrap">{item.reply.text}</p>
          {item.reply.url && <a href={item.reply.url} target="_blank" rel="noreferrer" className="mt-1 inline-flex items-center gap-1 underline">View reply <ExternalLink size={10} /></a>}
        </div>
      )}

      {!done && (
        <div className="mt-3 space-y-2">
          <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={3}
            placeholder="Type guidance and hit Draft, or write the reply yourself" className="text-[13px]" />
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={() => run('draft')} disabled={!!busy || !item.content} className="h-8 gap-1.5 border-slate-700 text-xs">
              {busy === 'draft' ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />} {item.draft ? 'Redraft' : 'Draft reply'}
            </Button>
            <Button onClick={() => run('send')} disabled={!!busy || !text.trim() || !(canReply || linkedin) || text.length > limit}
              title={linkedin ? 'Records the reply you pasted on LinkedIn' : canReply ? 'Post this reply on X' : 'Connect the X account in Settings → Connections to reply'}
              className="h-8 gap-1.5 bg-pretzel-pollen text-xs font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
              {busy === 'send' ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />} {linkedin ? 'Mark replied' : 'Send reply'}
            </Button>
            <span className={cn('text-[11px]', text.length > limit ? 'text-red-400' : 'text-slate-500')}>{text.length}/{limit}</span>
            {item.draftSource && item.draft && <SourceTag source={item.draftSource} model={null} />}
            {(item.flaggedWords?.length ?? 0) > 0 && <span className="text-[11px] text-amber-300">Check wording: {item.flaggedWords!.join(', ')}</span>}
          </div>
          {item.expert && !item.expert.passed && item.draft && (
            <div className="space-y-1 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-200">
              <p className="font-semibold">Product expert did not pass the drafted reply. Check it before sending.</p>
              {item.expert.issues.map((issue) => <p key={issue}>{issue}</p>)}
            </div>
          )}
          {error && <p className="text-[12px] text-red-400">{error}</p>}
        </div>
      )}
    </div>
  );
}

export function EngagementPanel() {
  const [items, setItems] = useState<EngagementItem[] | null>(null);
  const [status, setStatus] = useState<EngagementStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [view, setView] = useState<'open' | 'all'>('open');

  const load = useCallback(async () => {
    try {
      const r = await fetchEngagement();
      setItems(r.items);
      setStatus(r.status);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  usePolling(load, 120_000);

  const sync = async () => {
    setSyncing(true);
    try {
      const r = await syncEngagement();
      setItems(r.items);
      setStatus(r.status);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSyncing(false);
    }
  };

  const replace = (next: EngagementItem) => setItems((prev) => (prev ?? []).map((i) => (i.id === next.id ? next : i)));
  const shown = (items ?? []).filter((i) => view === 'all' || i.status === 'new' || i.status === 'drafted');

  return (
    <div className="space-y-4" data-testid="engagement-panel">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#2F2A25] bg-[#1A1714] px-4 py-3">
        <div className="flex items-center gap-2 text-[13px] text-slate-300">
          <AtSign size={15} className="text-sky-400" />
          {status?.configured
            ? <>Watching mentions of <span className="font-semibold text-slate-100">@{status.username}</span> · {status.open} open · {status.replied} replied{status.skipped ? ` · ${status.skipped} skipped as spam` : ''}</>
            : <span className="text-amber-300">X isn&apos;t connected: set TWITTER_BEARER_TOKEN and TWITTER_USERNAME on the backend.</span>}
          {status?.linkedin?.configured && <span>· LinkedIn comments via Gmail</span>}
          {status?.lastSyncAt && <span className="text-[11px] text-slate-500">· synced {ago(status.lastSyncAt)} ago</span>}
        </div>
        <div className="flex items-center gap-2">
          <div className="flex rounded-lg bg-white/5 p-0.5">
            {(['open', 'all'] as const).map((v) => (
              <button key={v} onClick={() => setView(v)}
                className={cn('rounded-md px-2.5 py-1 text-[11px] font-medium', view === v ? 'bg-pretzel-pollen text-[#1C1406]' : 'text-slate-400')}>
                {v === 'open' ? 'Needs a reply' : 'All'}
              </button>
            ))}
          </div>
          <Button variant="outline" onClick={sync} disabled={syncing || !(status?.configured || status?.linkedin?.configured)} className="h-8 gap-1.5 border-slate-700 text-xs">
            <RefreshCw size={12} className={syncing ? 'animate-spin' : ''} /> Check now
          </Button>
        </div>
      </div>

      {status?.lastError && (
        <div className="flex items-center gap-2 rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2 text-[12px] text-red-200">
          <AlertTriangle size={13} className="text-red-400" /> {status.lastError}
        </div>
      )}
      {status?.linkedin?.lastError && (
        <div className="flex items-center gap-2 rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2 text-[12px] text-red-200">
          <AlertTriangle size={13} className="text-red-400" /> {status.linkedin.lastError}
        </div>
      )}
      {status?.configured && !status.canReply && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-500/20 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-200">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-amber-400" />
          Mentions are read-only. To send replies from here, connect the posting account: Settings → Connections → X →
          Connect X account.
        </div>
      )}
      {error && !items && <p className="text-[13px] text-red-400">Couldn&apos;t load mentions: {error}</p>}

      {items && shown.length === 0 && (
        <div className="rounded-xl border border-dashed border-slate-700 p-10 text-center text-[13px] text-slate-400">
          {status?.configured || status?.linkedin?.configured ? 'No mentions or comments waiting for a reply.' : 'Connect X to see who is talking to you.'}
        </div>
      )}
      <div className="grid gap-3 xl:grid-cols-2">
        {shown.map((i) => <MentionCard key={i.id} item={i} canReply={!!status?.canReply} onChanged={replace} />)}
      </div>
    </div>
  );
}
