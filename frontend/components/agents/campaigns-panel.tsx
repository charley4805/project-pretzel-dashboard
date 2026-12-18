'use client';

/**
 * Social Hub → Campaigns.
 *
 * A campaign is a named push (goal, audience, angles, dates, posts/week). Its id is
 * the utm_campaign on every link the agent writes for it, so visits and signups are
 * measured, not typed in. Active campaigns get first claim on autopilot slots, and
 * "Draft posts" asks the social agent for a batch that lands in the approval queue.
 */

import { useCallback, useState } from 'react';
import {
  CalendarRange, Loader2, Megaphone, Pause, Pencil, Play, Plus, Sparkles, Trash2, X,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { usePolling } from '@/lib/use-polling';
import { Button } from '@/components/ui/button';
import {
  createCampaign, deleteCampaign, fetchCampaigns, generateCampaignPosts, updateCampaign,
  type CampaignInput, type CampaignRecord, type CampaignStatus,
} from '@/lib/api';

const STATUS_STYLE: Record<CampaignStatus, string> = {
  active: 'bg-emerald-500/15 text-emerald-400',
  draft: 'bg-slate-700/40 text-slate-300',
  paused: 'bg-amber-500/15 text-amber-400',
  completed: 'bg-sky-500/15 text-sky-400',
};

const PLATFORMS = [
  { key: 'linkedin', label: 'LinkedIn' },
  { key: 'twitter', label: 'X' },
];

const EMPTY: CampaignInput = {
  name: '', description: '', goal: '', audience: '', status: 'active', platforms: ['linkedin', 'twitter'],
  startDate: null, endDate: null, angles: [], landingUrl: '', postsPerWeek: 3,
};

const field = 'w-full rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-[13px] text-slate-100 outline-none focus:border-pretzel-pollen/60';

function CampaignForm({ initial, onSave, onCancel }: {
  initial: CampaignInput; onSave: (c: CampaignInput) => Promise<void>; onCancel: () => void;
}) {
  const [c, setC] = useState<CampaignInput>(initial);
  const [anglesText, setAnglesText] = useState(initial.angles.join('\n'));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = <K extends keyof CampaignInput>(k: K, v: CampaignInput[K]) => setC((p) => ({ ...p, [k]: v }));

  const submit = async () => {
    setSaving(true);
    setError(null);
    try {
      await onSave({ ...c, angles: anglesText.split('\n').map((s) => s.trim()).filter(Boolean) });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="rounded-xl border border-pretzel-pollen/30 bg-[#1A1714] p-5" data-testid="campaign-form">
      <div className="grid gap-4 md:grid-cols-2">
        <label className="block md:col-span-2">
          <span className="text-[12px] text-slate-400">Name</span>
          <input className={field} value={c.name} maxLength={120} onChange={(e) => set('name', e.target.value)} placeholder="Spring remodel season push" />
        </label>
        <label className="block">
          <span className="text-[12px] text-slate-400">Goal</span>
          <input className={field} value={c.goal} onChange={(e) => set('goal', e.target.value)} placeholder="40 contractor signups" />
        </label>
        <label className="block">
          <span className="text-[12px] text-slate-400">Audience</span>
          <input className={field} value={c.audience} onChange={(e) => set('audience', e.target.value)} placeholder="Residential GCs running 3+ jobs at once" />
        </label>
        <label className="block md:col-span-2">
          <span className="text-[12px] text-slate-400">Angles (one per line; the agent rotates through them)</span>
          <textarea rows={4} className={field} value={anglesText} onChange={(e) => setAnglesText(e.target.value)}
            placeholder={'Change orders that never get billed\nThe 6pm homeowner text flood\nWhy subs no-show and how to stop it'} />
        </label>
        <label className="block">
          <span className="text-[12px] text-slate-400">Landing URL (UTM tags are added automatically)</span>
          <input className={field} value={c.landingUrl} onChange={(e) => set('landingUrl', e.target.value)} placeholder="https://projectpretzel.org" />
        </label>
        <label className="block">
          <span className="text-[12px] text-slate-400">Posts per week</span>
          <input type="number" min={1} max={21} className={field} value={c.postsPerWeek}
            onChange={(e) => set('postsPerWeek', Math.min(21, Math.max(1, Number(e.target.value) || 1)))} />
        </label>
        <label className="block">
          <span className="text-[12px] text-slate-400">Start date</span>
          <input type="date" className={field} value={c.startDate ?? ''} onChange={(e) => set('startDate', e.target.value || null)} />
        </label>
        <label className="block">
          <span className="text-[12px] text-slate-400">End date</span>
          <input type="date" className={field} value={c.endDate ?? ''} onChange={(e) => set('endDate', e.target.value || null)} />
        </label>
        <div>
          <span className="text-[12px] text-slate-400">Platforms</span>
          <div className="mt-1.5 flex gap-2">
            {PLATFORMS.map((p) => {
              const on = c.platforms.includes(p.key);
              return (
                <button key={p.key} type="button"
                  onClick={() => set('platforms', on ? c.platforms.filter((x) => x !== p.key) : [...c.platforms, p.key])}
                  className={cn('rounded-md px-3 py-1.5 text-[12px]', on ? 'bg-pretzel-pollen font-semibold text-[#1C1406]' : 'border border-slate-800 text-slate-400')}>
                  {p.label}
                </button>
              );
            })}
          </div>
        </div>
        <label className="block">
          <span className="text-[12px] text-slate-400">Status</span>
          <select className={field} value={c.status} onChange={(e) => set('status', e.target.value as CampaignStatus)}>
            <option value="active">Active (autopilot gives it slots)</option>
            <option value="draft">Draft</option>
            <option value="paused">Paused</option>
            <option value="completed">Completed</option>
          </select>
        </label>
        <label className="block md:col-span-2">
          <span className="text-[12px] text-slate-400">Notes for the agent (optional)</span>
          <textarea rows={2} className={field} value={c.description} onChange={(e) => set('description', e.target.value)} />
        </label>
      </div>
      {error && <p className="mt-3 text-[12px] text-red-400">{error}</p>}
      <div className="mt-4 flex gap-2">
        <Button onClick={submit} disabled={saving || !c.name.trim() || c.platforms.length === 0}
          className="h-9 bg-pretzel-pollen font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
          {saving && <Loader2 size={14} className="mr-1.5 animate-spin" />} Save campaign
        </Button>
        <Button variant="ghost" onClick={onCancel} className="h-9 text-slate-300">Cancel</Button>
      </div>
    </div>
  );
}

function CampaignCard({ c, onEdit, onChanged }: { c: CampaignRecord; onEdit: () => void; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const act = async (kind: 'generate' | 'toggle' | 'delete') => {
    if (kind === 'delete' && !window.confirm(`Delete "${c.name}"? Its posts stay in the queue.`)) return;
    setBusy(kind);
    setMsg(null);
    try {
      if (kind === 'generate') {
        const r = await generateCampaignPosts(c.id, 3);
        setMsg(`${r.posts.length} draft${r.posts.length === 1 ? '' : 's'} added to the Publishing queue for approval.`);
      } else if (kind === 'toggle') {
        await updateCampaign(c.id, { status: c.status === 'active' ? 'paused' : 'active' });
      } else {
        await deleteCampaign(c.id);
      }
      onChanged();
    } catch (e) {
      setMsg((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const stat = (label: string, v: number | null) => (
    <div>
      <div className="text-lg font-semibold text-slate-100">{v == null ? '—' : v.toLocaleString()}</div>
      <div className="text-[10px] uppercase tracking-wider text-slate-500">{label}</div>
    </div>
  );

  return (
    <div className="rounded-xl border border-[#2F2A25] bg-[#1A1714] p-4" data-testid={`campaign-${c.id}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold text-slate-100">{c.name}</span>
            <span className={cn('rounded px-1.5 py-0.5 text-[10px] font-semibold', STATUS_STYLE[c.status])}>{c.status}</span>
          </div>
          <p className="mt-0.5 text-[12px] text-slate-400">
            {[c.goal && `Goal: ${c.goal}`, c.audience].filter(Boolean).join(' · ') || 'No goal set'}
          </p>
          <p className="mt-0.5 flex items-center gap-1 text-[11px] text-slate-500">
            <CalendarRange size={11} /> {c.startDate ?? 'now'} → {c.endDate ?? 'open-ended'} · {c.postsPerWeek}/week ·{' '}
            {c.platforms.map((p) => (p === 'twitter' ? 'X' : p)).join(', ')} · <code className="font-mono">utm_campaign={c.id}</code>
          </p>
        </div>
        <div className="flex shrink-0 gap-1">
          <button onClick={onEdit} title="Edit" className="grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-800"><Pencil size={14} /></button>
          <button onClick={() => act('toggle')} disabled={!!busy} title={c.status === 'active' ? 'Pause' : 'Activate'}
            className="grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-800">
            {c.status === 'active' ? <Pause size={14} /> : <Play size={14} />}
          </button>
          <button onClick={() => act('delete')} disabled={!!busy} title="Delete" className="grid h-8 w-8 place-items-center rounded-lg text-slate-500 hover:bg-red-500/10 hover:text-red-400"><Trash2 size={14} /></button>
        </div>
      </div>

      <div className="mt-4 grid grid-cols-3 gap-3 sm:grid-cols-6">
        {stat('Posts', c.posts)}
        {stat('Awaiting you', c.awaitingApproval)}
        {stat('Scheduled', c.scheduled)}
        {stat('Published', c.published)}
        {stat('Visits', c.visits)}
        {stat('Signups', c.signups)}
      </div>

      {c.angles.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {c.angles.map((a) => <span key={a} className="rounded bg-slate-800/60 px-1.5 py-0.5 text-[11px] text-slate-300">{a}</span>)}
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Button onClick={() => act('generate')} disabled={!!busy} variant="outline" className="h-8 gap-1.5 border-slate-700 text-xs text-slate-200">
          {busy === 'generate' ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />} Draft 3 posts
        </Button>
        {msg && <span className="text-[12px] text-slate-400">{msg}</span>}
      </div>
    </div>
  );
}

export function CampaignsPanel({ onChanged }: { onChanged?: () => void } = {}) {
  const [items, setItems] = useState<CampaignRecord[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<CampaignRecord | 'new' | null>(null);

  const load = useCallback(async () => {
    try {
      setItems(await fetchCampaigns());
      setError(null);
      onChanged?.();
    } catch (e) {
      setError((e as Error).message);
    }
  }, [onChanged]);
  usePolling(load, 60_000);

  const save = async (input: CampaignInput) => {
    if (editing === 'new') await createCampaign(input);
    else if (editing) await updateCampaign(editing.id, input);
    setEditing(null);
    await load();
  };

  const toInput = (c: CampaignRecord): CampaignInput => ({
    name: c.name, description: c.description, goal: c.goal, audience: c.audience, status: c.status,
    platforms: c.platforms, startDate: c.startDate, endDate: c.endDate, angles: c.angles,
    landingUrl: c.landingUrl, postsPerWeek: c.postsPerWeek,
  });

  return (
    <div className="space-y-4" data-testid="campaigns-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-[13px] text-slate-400">
          Active campaigns get first claim on autopilot slots up to their posts/week. Visits and signups come from UTM-tagged links.
        </p>
        {editing === null && (
          <Button onClick={() => setEditing('new')} className="h-9 gap-1.5 bg-pretzel-pollen font-semibold text-[#1C1406] hover:bg-[#FFD47A]">
            <Plus size={15} /> New campaign
          </Button>
        )}
      </div>

      {editing !== null && (
        <div className="relative">
          <button onClick={() => setEditing(null)} className="absolute right-3 top-3 text-slate-500 hover:text-slate-300" aria-label="Close"><X size={16} /></button>
          <CampaignForm initial={editing === 'new' ? EMPTY : toInput(editing)} onSave={save} onCancel={() => setEditing(null)} />
        </div>
      )}

      {error && !items && <p className="text-[13px] text-red-400">Couldn&apos;t load campaigns: {error}</p>}
      {items && items.length === 0 && editing === null && (
        <div className="rounded-xl border border-dashed border-slate-700 p-10 text-center">
          <Megaphone size={28} className="mx-auto text-slate-500" />
          <p className="mt-2 text-sm font-medium text-slate-300">No campaigns yet</p>
          <p className="mt-1 text-[12px] text-slate-500">Create one, give it 3–5 angles, and the agent drafts posts for it.</p>
        </div>
      )}
      <div className="grid gap-4 xl:grid-cols-2">
        {(items ?? []).map((c) => <CampaignCard key={c.id} c={c} onEdit={() => setEditing(c)} onChanged={load} />)}
      </div>
    </div>
  );
}
