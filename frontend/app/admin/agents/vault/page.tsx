'use client';

/**
 * Knowledge vault: the facts the support agent may tell customers.
 *
 * Every article is either confirmed (a person checked it; the agent grounds
 * replies in it) or needs an answer (a question for the owner; never shown to a
 * customer). The page used to be a hard-coded mock that the agent never read;
 * it now edits the backend vault directly.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  BookOpen, Search, Plus, CheckCircle2, CircleHelp, Save, X, Trash2, ShieldCheck, Loader2, AlertTriangle, Undo2,
} from 'lucide-react';
import {
  fetchKnowledgeVault, createVaultArticle, updateVaultArticle, deleteVaultArticle,
  type VaultArticle, type VaultCategory, type VaultStatus,
} from '@/lib/api';
import { fetchKbStatus } from '@/lib/knowledge';

const CATEGORIES: { key: VaultCategory; label: string; usedBy: string }[] = [
  { key: 'support', label: 'Support', usedBy: 'Support agent drafts' },
  { key: 'social', label: 'Social', usedBy: 'Reference for the social agent' },
  { key: 'leadgen', label: 'Lead gen', usedBy: 'Reference for the lead-gen agent' },
  { key: 'general', label: 'General', usedBy: 'Support agent drafts' },
];
const categoryLabel = (c: VaultCategory) => CATEGORIES.find((x) => x.key === c)?.label ?? c;

type StatusFilter = 'needs_review' | 'verified' | 'all';
type Draft = Omit<VaultArticle, 'id'> & { id?: string };

const EMPTY: Draft = { category: 'support', title: '', content: '', tags: [], status: 'verified', question: '' };
const isDraftText = (s: string) => s.trim().toUpperCase().startsWith('DRAFT, UNCONFIRMED');
// Decisions only the owner can make; the server refuses to confirm while any remain.
const openDecisions = (s: string) => s.match(/\[DECIDE:[^\]]*\]/gi) ?? [];

function when(iso?: string | null) {
  if (!iso) return '';
  const d = new Date(iso);
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

export default function KnowledgeVault() {
  const [articles, setArticles] = useState<VaultArticle[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('needs_review');
  const [category, setCategory] = useState<VaultCategory | 'all'>('all');
  const [search, setSearch] = useState('');
  // Once the knowledge base exists, the support agent reads it instead of this vault.
  const [kbLive, setKbLive] = useState(false);
  useEffect(() => { fetchKbStatus().then((s) => setKbLive(s.ready)).catch(() => setKbLive(false)); }, []);
  const [editing, setEditing] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await fetchKnowledgeVault();
      setArticles(data);
      setLoadError(null);
      return data;
    } catch (e) {
      setLoadError((e as Error).message);
      return null;
    } finally {
      setLoading(false);
    }
  }, []);

  // Deep link from the Support console: /admin/agents/vault?article=kv-1
  useEffect(() => {
    load().then((data) => {
      const wanted = new URLSearchParams(window.location.search).get('article');
      const hit = wanted && data?.find((a) => a.id === wanted);
      if (hit) openEditor(hit);
    });
  }, [load]);

  const counts = useMemo(() => {
    const support = articles.filter((a) => a.category === 'support' || a.category === 'general');
    return {
      needs: articles.filter((a) => a.status === 'needs_review').length,
      verified: articles.filter((a) => a.status === 'verified').length,
      supportVerified: support.filter((a) => a.status === 'verified').length,
      supportTotal: support.length,
    };
  }, [articles]);

  const filtered = articles.filter((a) => {
    if (statusFilter !== 'all' && a.status !== statusFilter) return false;
    if (category !== 'all' && a.category !== category) return false;
    const q = search.trim().toLowerCase();
    return !q || [a.title, a.content, a.question ?? '', ...a.tags].some((t) => t.toLowerCase().includes(q));
  });

  function openEditor(a?: VaultArticle) {
    setEditError(null);
    setEditing(a ? { ...a, question: a.question ?? '' } : { ...EMPTY, category: category === 'all' ? 'support' : category });
  }

  async function save(status: VaultStatus) {
    if (!editing) return;
    setSaving(true);
    setEditError(null);
    const body = {
      title: editing.title,
      content: editing.content,
      tags: editing.tags,
      category: editing.category,
      question: editing.question || null,
      status,
    };
    try {
      const saved = editing.id ? await updateVaultArticle(editing.id, body) : await createVaultArticle(body);
      setArticles((prev) => (editing.id ? prev.map((a) => (a.id === saved.id ? saved : a)) : [...prev, saved]));
      setEditing(null);
    } catch (e) {
      setEditError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function remove() {
    if (!editing?.id || !window.confirm(`Delete "${editing.title}"? The agent will stop using it.`)) return;
    setSaving(true);
    try {
      await deleteVaultArticle(editing.id);
      setArticles((prev) => prev.filter((a) => a.id !== editing.id));
      setEditing(null);
    } catch (e) {
      setEditError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const decisions = editing ? openDecisions(editing.content) : [];
  const canConfirm = !!editing && editing.content.trim().length > 0 && !isDraftText(editing.content)
    && decisions.length === 0 && editing.title.trim().length > 0;

  return (
    <div className="p-4 md:p-8 space-y-4">
      {kbLive && (
        <div className="rounded-lg border border-amber-400/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
          <p className="font-medium">The support agent now reads the Knowledge base, not this vault.</p>
          <p className="mt-0.5 text-amber-200/80">
            Edits here no longer reach customers. Use <a className="underline" href="/admin/agents/knowledge">Knowledge → Import Vault</a> to
            copy these articles over, then manage them there.
          </p>
        </div>
      )}
      {/* How the vault is used */}
      <div className="card-dark p-4 flex gap-3 items-start">
        <ShieldCheck size={18} className="shrink-0 mt-0.5" style={{ color: '#3FB0BB' }} />
        <div className="text-xs leading-relaxed" style={{ color: '#E2DCD3' }}>
          <p className="font-semibold text-white text-sm mb-0.5">The support agent only tells customers what's confirmed here.</p>
          Questions that still need an answer are never used in a reply. When a ticket touches one, the agent says it's
          checking with the team, and the Support console links you back here to answer it.
        </div>
      </div>

      {/* Stats */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {[
          { label: 'Needs your answer', value: counts.needs, color: '#FFC857', icon: CircleHelp },
          { label: 'Confirmed', value: counts.verified, color: '#34d399', icon: CheckCircle2 },
          { label: 'Support topics confirmed', value: `${counts.supportVerified} / ${counts.supportTotal}`, color: '#3FB0BB', icon: BookOpen },
          { label: 'Total articles', value: articles.length, color: '#ABA295', icon: BookOpen },
        ].map((s) => (
          <div key={s.label} className="metric-card">
            <div className="flex items-center justify-between mb-1">
              <span className="text-[11px] font-medium" style={{ color: '#ABA295' }}>{s.label}</span>
              <s.icon size={16} style={{ color: s.color }} />
            </div>
            <div className="text-xl font-bold text-white">{loading ? '–' : s.value}</div>
          </div>
        ))}
      </div>

      {/* Filters */}
      <div className="flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
        <div className="flex flex-wrap items-center gap-1.5">
          {([
            ['needs_review', `Needs answer (${counts.needs})`],
            ['verified', `Confirmed (${counts.verified})`],
            ['all', 'All'],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              onClick={() => setStatusFilter(key)}
              className="px-3 py-2 rounded-md text-xs font-semibold transition-all"
              style={{
                background: statusFilter === key ? 'rgba(255,200,87,0.1)' : 'transparent',
                color: statusFilter === key ? '#FFC857' : '#8C8478',
                border: statusFilter === key ? '1px solid rgba(255,200,87,0.25)' : '1px solid transparent',
              }}
            >
              {label}
            </button>
          ))}
          <select value={category} onChange={(e) => setCategory(e.target.value as VaultCategory | 'all')} className="select-dark w-auto text-xs">
            <option value="all">All categories</option>
            {CATEGORIES.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
          </select>
        </div>
        <div className="flex items-center gap-2">
          <div className="relative flex-1 md:w-64">
            <Search size={13} className="absolute left-3 top-1/2 -translate-y-1/2" style={{ color: '#ABA295' }} />
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search articles…" className="input-dark pl-8" />
          </div>
          <button onClick={() => openEditor()} className="btn-primary text-xs whitespace-nowrap"><Plus size={12} /> New article</button>
        </div>
      </div>

      {/* List */}
      {loadError ? (
        <div className="card-dark p-6 text-center text-sm text-red-300 flex flex-col items-center gap-2">
          <AlertTriangle size={20} />
          Couldn't load the vault: {loadError}
          <button onClick={() => { setLoading(true); void load(); }} className="btn-secondary text-xs mt-1">Retry</button>
        </div>
      ) : loading ? (
        <div className="card-dark p-6 flex justify-center"><Loader2 size={18} className="animate-spin text-slate-400" /></div>
      ) : filtered.length === 0 ? (
        <div className="card-dark p-8 text-center text-sm" style={{ color: '#ABA295' }}>
          {statusFilter === 'needs_review' && counts.needs === 0
            ? 'Every question is answered. New ones appear when tickets need facts the vault doesn’t have.'
            : 'No articles match.'}
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
          <AnimatePresence initial={false}>
            {filtered.map((a) => {
              const needs = a.status === 'needs_review';
              return (
                <motion.button
                  key={a.id}
                  layout
                  initial={{ opacity: 0, y: 6 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0 }}
                  onClick={() => openEditor(a)}
                  className="card-dark p-4 text-left flex flex-col gap-2 hover:-translate-y-0.5 transition-transform"
                  style={{ borderColor: needs ? 'rgba(255,200,87,0.3)' : undefined }}
                >
                  <div className="flex items-center gap-1.5 flex-wrap">
                    {needs ? (
                      <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-1.5 py-0.5 rounded bg-amber-400/10 text-amber-300">
                        <CircleHelp size={10} /> Needs answer
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-[10px] font-semibold px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-300">
                        <CheckCircle2 size={10} /> Confirmed{a.verifiedAt ? ` ${when(a.verifiedAt)}` : ''}
                      </span>
                    )}
                    <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-800/60 text-slate-400">{categoryLabel(a.category)}</span>
                  </div>
                  <h4 className="text-sm font-semibold text-white">{a.title}</h4>
                  {needs && a.question && <p className="text-xs leading-relaxed" style={{ color: '#FFE3A3' }}>{a.question}</p>}
                  {needs && openDecisions(a.content).length > 0 && (
                    <p className="text-[10px] font-semibold text-amber-300/90">
                      {openDecisions(a.content).length} decision{openDecisions(a.content).length === 1 ? '' : 's'} for you
                    </p>
                  )}
                  {needs && a.content && openDecisions(a.content).length === 0 && (a.sources?.length ?? 0) > 0 && (
                    <p className="text-[10px] font-semibold text-sky-300/90">Drafted from the code: check and confirm</p>
                  )}
                  {a.content && (
                    <p className="text-xs leading-relaxed line-clamp-3" style={{ color: '#ABA295' }}>
                      {needs && isDraftText(a.content) ? <span className="text-amber-400/80">Unverified draft: </span> : null}
                      {a.content.replace(/^DRAFT, unconfirmed:\s*/i, '')}
                    </p>
                  )}
                  {a.tags.length > 0 && (
                    <div className="flex flex-wrap gap-1 mt-auto pt-1">
                      {a.tags.slice(0, 5).map((t) => (
                        <span key={t} className="text-[10px] px-1 py-0.5 rounded" style={{ background: 'rgba(255,255,255,0.06)', color: '#ABA295' }}>{t}</span>
                      ))}
                    </div>
                  )}
                </motion.button>
              );
            })}
          </AnimatePresence>
        </div>
      )}

      {/* Editor */}
      <AnimatePresence>
        {editing && (
          <motion.div
            initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
            className="fixed inset-0 z-50 flex items-end md:items-center justify-center p-0 md:p-6"
            style={{ background: 'rgba(0,0,0,0.6)', backdropFilter: 'blur(4px)' }}
            onClick={() => !saving && setEditing(null)}
          >
            <motion.div
              initial={{ y: 20, opacity: 0 }} animate={{ y: 0, opacity: 1 }} exit={{ y: 20, opacity: 0 }}
              className="card-dark w-full max-w-2xl max-h-[92dvh] flex flex-col rounded-b-none md:rounded-b-xl"
              style={{ background: '#1A1714' }}
              onClick={(e) => e.stopPropagation()}
              role="dialog"
              aria-label={editing.id ? `Edit ${editing.title}` : 'New article'}
            >
              <div className="flex items-center justify-between gap-2 p-4" style={{ borderBottom: '1px solid #2F2A25' }}>
                <input
                  value={editing.title}
                  onChange={(e) => setEditing({ ...editing, title: e.target.value })}
                  placeholder="Title, e.g. Refund policy"
                  className="input-dark flex-1 text-sm font-semibold"
                />
                <button onClick={() => setEditing(null)} className="btn-secondary text-xs px-2.5 py-1.5" aria-label="Close"><X size={12} /></button>
              </div>

              <div className="p-4 space-y-3 overflow-y-auto">
                {editing.question && (
                  <div className="rounded-lg p-3 text-xs leading-relaxed" style={{ background: 'rgba(255,200,87,0.08)', color: '#FFE3A3', border: '1px solid rgba(255,200,87,0.2)' }}>
                    <span className="font-semibold">Question to answer: </span>{editing.question}
                  </div>
                )}
                {isDraftText(editing.content) && (
                  <div className="flex gap-2 rounded-lg p-3 text-xs" style={{ background: 'rgba(252,129,74,0.08)', color: '#FDBA9A', border: '1px solid rgba(252,129,74,0.25)' }}>
                    <AlertTriangle size={14} className="shrink-0 mt-0.5" />
                    This text was invented as a placeholder. Check every fact, rewrite it, and remove the “DRAFT, unconfirmed” prefix before confirming.
                  </div>
                )}
                {editing.reviewNotes && (
                  <div className="rounded-lg p-3 text-xs leading-relaxed whitespace-pre-line" style={{ background: 'rgba(56,189,248,0.07)', color: '#BAE6FD', border: '1px solid rgba(56,189,248,0.2)' }}>
                    <span className="font-semibold">Before you confirm (only you see this): </span>{editing.reviewNotes}
                  </div>
                )}
                {decisions.length > 0 && (
                  <div className="flex gap-2 rounded-lg p-3 text-xs" style={{ background: 'rgba(252,129,74,0.08)', color: '#FDBA9A', border: '1px solid rgba(252,129,74,0.25)' }}>
                    <AlertTriangle size={14} className="shrink-0 mt-0.5" />
                    <div>
                      <p className="font-semibold mb-1">Replace {decisions.length === 1 ? 'this placeholder' : `these ${decisions.length} placeholders`} with your answer:</p>
                      <ul className="list-disc pl-4 space-y-0.5">
                        {decisions.map((d, i) => <li key={i}>{d.replace(/^\[DECIDE:\s*/i, '').replace(/\]$/, '')}</li>)}
                      </ul>
                    </div>
                  </div>
                )}
                <div>
                  <label className="text-[10px] font-bold uppercase tracking-wider mb-1 block" style={{ color: '#ABA295' }}>Answer (what the agent may tell customers)</label>
                  <textarea
                    value={editing.content}
                    onChange={(e) => setEditing({ ...editing, content: e.target.value })}
                    rows={8}
                    placeholder="Write the facts plainly: numbers, where to click, who handles what, what not to promise."
                    className="input-dark w-full h-auto min-h-[180px] py-2 resize-y text-xs leading-relaxed"
                  />
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="text-[10px] font-bold uppercase tracking-wider mb-1 block" style={{ color: '#ABA295' }}>Category</label>
                    <select value={editing.category} onChange={(e) => setEditing({ ...editing, category: e.target.value as VaultCategory })} className="select-dark">
                      {CATEGORIES.map((c) => <option key={c.key} value={c.key}>{c.label} · {c.usedBy}</option>)}
                    </select>
                  </div>
                  <div>
                    <label className="text-[10px] font-bold uppercase tracking-wider mb-1 block" style={{ color: '#ABA295' }}>Keywords (help the agent find it)</label>
                    <input
                      value={editing.tags.join(', ')}
                      onChange={(e) => setEditing({ ...editing, tags: e.target.value.split(',').map((t) => t.trim()).filter(Boolean) })}
                      placeholder="refund, billing"
                      className="input-dark"
                    />
                  </div>
                </div>
                {(editing.sources?.length ?? 0) > 0 && (
                  <details className="text-[11px]" style={{ color: '#8C8478' }}>
                    <summary className="cursor-pointer select-none">Where this draft came from ({editing.sources!.length})</summary>
                    <ul className="mt-1 space-y-0.5 font-mono break-all">
                      {editing.sources!.map((src) => <li key={src}>{src}</li>)}
                    </ul>
                  </details>
                )}
                {editError && <p className="text-xs text-red-300">{editError}</p>}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 p-4" style={{ borderTop: '1px solid #2F2A25' }}>
                <div>
                  {editing.id && (
                    <button onClick={remove} disabled={saving} className="btn-secondary text-xs text-red-300"><Trash2 size={12} /> Delete</button>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {editing.status === 'verified' && editing.id ? (
                    <button onClick={() => save('needs_review')} disabled={saving} className="btn-secondary text-xs" title="Stop the agent from using this until it's re-confirmed">
                      <Undo2 size={12} /> Unconfirm
                    </button>
                  ) : (
                    <button onClick={() => save('needs_review')} disabled={saving || !editing.title.trim()} className="btn-secondary text-xs">
                      <Save size={12} /> Save, not confirmed
                    </button>
                  )}
                  <button
                    onClick={() => save('verified')}
                    disabled={saving || !canConfirm}
                    className="btn-primary text-xs disabled:opacity-50"
                    title={canConfirm ? 'The support agent will use this answer' : decisions.length ? 'Replace every [DECIDE: …] first' : 'Write a real answer first'}
                  >
                    {saving ? <Loader2 size={12} className="animate-spin" /> : <CheckCircle2 size={12} />}
                    {editing.status === 'verified' && editing.id ? 'Save' : 'Save & confirm'}
                  </button>
                </div>
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
