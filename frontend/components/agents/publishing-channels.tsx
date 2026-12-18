'use client';

/**
 * Settings → Social Agent → Publishing channels.
 *
 * The real switch for where approved posts go. Each row comes from
 * GET /social/publishing-channels: whether the network can be turned on (credentials
 * present, account connected), as which account, and why not. Saving overrides
 * SOCIAL_PUBLISHER on the backend and survives redeploys.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Facebook, Instagram, Link2, Linkedin, Loader2, Twitter } from 'lucide-react';
import { Switch } from '@/components/ui/switch';
import { cn } from '@/lib/utils';
import {
  fetchPublishingChannels, fetchXOAuthStatus, savePublishingChannels, saveXNoLinks, startXOAuth,
  type PublishingChannel, type PublishingChannels,
} from '@/lib/api';

const ICON: Record<PublishingChannel['id'], { icon: typeof Twitter; color: string }> = {
  twitter: { icon: Twitter, color: '#1DA1F2' },
  linkedin: { icon: Linkedin, color: '#0A66C2' },
  instagram: { icon: Instagram, color: '#E4405F' },
  facebook: { icon: Facebook, color: '#1877F2' },
};

const COST_NOTE: Partial<Record<PublishingChannel['id'], string>> = {
  twitter: 'X bills your developer account per request: about $0.015 per post and $0.20 per post with a link. '
    + 'Make sure a spending limit is set in the X console (Billing → Credits).',
};

export function PublishingChannelsCard({ onOpenConnections }: { onOpenConnections?: () => void }) {
  const [data, setData] = useState<PublishingChannels | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [waitingX, setWaitingX] = useState(false);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await fetchPublishingChannels());
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    load();
    return () => { if (timer.current) clearInterval(timer.current); };
  }, [load]);

  const enabledDirect = (d: PublishingChannels) =>
    d.channels.filter((c) => c.managedBy === 'dashboard' && c.enabled).map((c) => c.id);

  const toggle = async (c: PublishingChannel, on: boolean) => {
    if (!data) return;
    if (on && COST_NOTE[c.id] && !window.confirm(`Turn on publishing to ${c.name}?\n\n${COST_NOTE[c.id]}`)) return;
    const next = on ? [...enabledDirect(data), c.id] : enabledDirect(data).filter((id) => id !== c.id);
    setBusy(c.id);
    try {
      setData(await savePublishingChannels(next));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const toggleNoLinks = async (on: boolean) => {
    if (!on && !window.confirm('Allow links in X posts?\n\nX bills a post with a link at about $0.20 instead of $0.015.')) return;
    setBusy('x-links');
    try {
      setData(await saveXNoLinks(on));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const connectX = async () => {
    setError(null);
    const tab = window.open('', '_blank');
    try {
      const { url } = await startXOAuth();
      if (tab) tab.location.href = url;
      else window.location.href = url;
      setWaitingX(true);
      let tries = 0;
      if (timer.current) clearInterval(timer.current);
      timer.current = setInterval(async () => {
        tries += 1;
        try {
          const st = await fetchXOAuthStatus();
          if (st.connected || tries > 100) {
            if (timer.current) clearInterval(timer.current);
            setWaitingX(false);
            load();
          }
        } catch { /* keep polling */ }
      }, 3000);
    } catch (e) {
      tab?.close();
      setError((e as Error).message);
    }
  };

  return (
    <div className="bg-surface rounded-xl border border-slate-800 p-6 shadow-sm" data-testid="publishing-channels">
      <div className="flex flex-wrap items-start justify-between gap-2 mb-1">
        <h3 className="text-base font-semibold text-slate-100">Publishing channels</h3>
        {data && (
          <span className="text-[11px] text-slate-500">
            {data.source === 'dashboard' ? 'Set here' : `From SOCIAL_PUBLISHER${data.envValue ? ` = ${data.envValue}` : ' (unset)'}`}
          </span>
        )}
      </div>
      <p className="text-[12px] text-slate-500 mb-5">
        Where approved and scheduled posts are published. Off everywhere means dry run: posts are recorded, not sent.
      </p>

      {!data && !error && (
        <div className="flex items-center gap-2 text-[13px] text-slate-500"><Loader2 size={14} className="animate-spin" /> Checking channels…</div>
      )}

      {data && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {data.channels.map((c) => {
            const { icon: Icon, color } = ICON[c.id];
            const canToggle = c.managedBy === 'dashboard' && (c.ready || c.enabled);
            return (
              <div key={c.id} className={cn('rounded-lg border p-4', c.live ? 'border-emerald-500/25' : 'border-slate-800')}
                data-testid={`channel-${c.id}`}>
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-9 h-9 shrink-0 rounded-lg flex items-center justify-center" style={{ backgroundColor: `${color}1f` }}>
                      <Icon size={17} style={{ color }} />
                    </div>
                    <div className="min-w-0">
                      <p className="text-[13px] font-semibold text-slate-100">{c.name}</p>
                      <p className="text-[11px] text-slate-500 truncate">
                        {c.live
                          ? <span className="text-emerald-400 inline-flex items-center gap-1"><CheckCircle2 size={11} /> Publishing{c.account ? ` as ${c.account}` : ''}</span>
                          : c.ready ? `Ready${c.account ? ` · ${c.account}` : ''} · off` : 'Not connected'}
                      </p>
                    </div>
                  </div>
                  {busy === c.id
                    ? <Loader2 size={16} className="animate-spin text-slate-400" />
                    : (
                      <Switch
                        checked={c.enabled}
                        disabled={!canToggle || !!busy}
                        onCheckedChange={(on) => toggle(c, on)}
                        aria-label={`Publish to ${c.name}`}
                      />
                    )}
                </div>
                {!c.ready && c.reason && (
                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                    <p className="text-[11px] text-amber-300/90">{c.reason}</p>
                    {c.id === 'twitter' && c.reason.includes('Connect the X account') && (
                      <button onClick={connectX} disabled={waitingX}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-pretzel-pollen px-3 py-1.5 text-xs font-semibold text-[#1c1406] hover:opacity-90 disabled:opacity-50">
                        {waitingX ? <Loader2 size={12} className="animate-spin" /> : <Link2 size={12} />}
                        {waitingX ? 'Waiting for x.com…' : 'Connect X account'}
                      </button>
                    )}
                    {c.id !== 'twitter' && onOpenConnections && c.managedBy === 'dashboard' && (
                      <button onClick={onOpenConnections} className="text-[11px] font-medium text-pretzel-pollen hover:underline">
                        Open Connections
                      </button>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {data && (
        <div className="mt-4 flex items-center justify-between gap-4 rounded-lg border border-slate-800 p-4" data-testid="x-no-links">
          <div>
            <p className="text-[13px] font-semibold text-slate-100">No links on X</p>
            <p className="text-[11px] text-slate-500">
              X bills a post with a link about 13x a plain one ($0.20 vs $0.015). When on, links are taken out of the X
              version of every post (LinkedIn keeps them) and replies with links are blocked.
            </p>
          </div>
          {busy === 'x-links'
            ? <Loader2 size={16} className="animate-spin text-slate-400" />
            : <Switch checked={data.xNoLinks} disabled={!!busy} onCheckedChange={toggleNoLinks} aria-label="No links on X" />}
        </div>
      )}

      {data && !data.ok && data.reason && (
        <p className="mt-4 flex items-center gap-1.5 text-[12px] text-red-400"><AlertTriangle size={13} /> {data.reason}</p>
      )}
      {error && <p className="mt-4 flex items-center gap-1.5 text-[12px] text-red-400"><AlertTriangle size={13} /> {error}</p>}
    </div>
  );
}
