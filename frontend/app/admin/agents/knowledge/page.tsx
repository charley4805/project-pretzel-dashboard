'use client';

/**
 * Knowledge base (RAG): upload documents, review them, approve what may be served.
 *
 * Lifecycle: upload or edit -> Draft (never served) -> Approve (indexed, served)
 * -> Retire (unserved). Only approved documents reach the support agent, and
 * customer-facing search only ever sees `public` ones; that filter lives in the
 * database function, not here.
 */

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import {
  Library, Upload, FileText, Search, CheckCircle2, Archive, Undo2, Save, Loader2, AlertTriangle, XCircle,
  Download, RefreshCw, Inbox, Globe, Lock, Clock, X,
} from 'lucide-react';
import { AgentApiError } from '@/lib/api';
import {
  KB_TOPICS, approveKbDoc, fetchKbDoc, fetchKbDocs, fetchKbStatus, importVaultToKb, reindexKb, restoreKbDoc,
  retireKbDoc, searchKb, updateKbDoc, uploadKbDocs,
  type KbAudience, type KbDefaults, type KbDoc, type KbDocSummary, type KbSearchHit, type KbStatus, type KbStatusInfo,
  type KbUploadResult,
} from '@/lib/knowledge';

const errText = (e: unknown, fallback: string) => (e instanceof AgentApiError ? e.message : fallback);
const day = (iso?: string | null) => (iso ? new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) : '—');
const MAX_FILE_BYTES = 200_000;

const STATUS_STYLE: Record<KbStatus, string> = {
  draft: 'bg-amber-500/10 text-amber-300 border-amber-400/30',
  approved: 'bg-emerald-500/10 text-emerald-300 border-emerald-400/30',
  retired: 'bg-slate-800 text-slate-400 border-slate-700',
};

function StatusPill({ status, stale }: { status: KbStatus; stale?: boolean }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium capitalize ${STATUS_STYLE[status]}`}>{status}</span>
      {stale && <span className="rounded-full border border-rose-400/30 bg-rose-500/10 px-2 py-0.5 text-[10px] text-rose-300">Stale</span>}
    </span>
  );
}

function AudiencePill({ audience }: { audience: KbAudience }) {
  return audience === 'public' ? (
    <span className="inline-flex items-center gap-1 text-[11px] text-sky-300"><Globe size={11} /> Public</span>
  ) : (
    <span className="inline-flex items-center gap-1 text-[11px] text-slate-400"><Lock size={11} /> Internal</span>
  );
}

const field = 'w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 focus:border-teal-500 focus:outline-none';
const btn = 'inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-sm font-medium disabled:opacity-50 transition-colors';

// ── Upload ──────────────────────────────────────────────────────────────────

function UploadCard({ onDone }: { onDone: () => void }) {
  const [mode, setMode] = useState<'files' | 'paste'>('files');
  const [files, setFiles] = useState<{ name: string; text: string }[]>([]);
  const [paste, setPaste] = useState('');
  const [defaults, setDefaults] = useState<KbDefaults>({ audience: 'internal', topic: 'product' });
  const [busy, setBusy] = useState(false);
  const [results, setResults] = useState<KbUploadResult[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  const readFiles = async (list: FileList | null) => {
    if (!list) return;
    setError(null);
    const out: { name: string; text: string }[] = [];
    for (const f of Array.from(list)) {
      if (!/\.(md|markdown|txt)$/i.test(f.name)) { setError(`${f.name}: only .md and .txt files are supported.`); continue; }
      if (f.size > MAX_FILE_BYTES) { setError(`${f.name} is over 200 KB. Split it by topic.`); continue; }
      out.push({ name: f.name, text: await f.text() });
    }
    setFiles((prev) => [...prev.filter((p) => !out.some((o) => o.name === p.name)), ...out].slice(0, 25));
  };

  const submit = async () => {
    const payload = mode === 'files' ? files : [{ text: paste }];
    if (!payload.length || (mode === 'paste' && !paste.trim())) return;
    setBusy(true);
    setError(null);
    try {
      const d = { ...defaults };
      if (mode === 'files') delete d.title;
      const r = await uploadKbDocs(payload, d);
      setResults(r.results);
      if (r.results.some((x) => x.ok)) {
        setFiles([]);
        setPaste('');
        onDone();
      }
    } catch (e) {
      setError(errText(e, 'Upload failed'));
    } finally {
      setBusy(false);
    }
  };

  const set = (k: keyof KbDefaults, v: string) => setDefaults((d) => ({ ...d, [k]: v || undefined }));

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
        <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2"><Upload size={15} className="text-teal-400" /> Add knowledge</h2>
        <div className="flex rounded-lg border border-slate-700 p-0.5 text-xs">
          {(['files', 'paste'] as const).map((m) => (
            <button key={m} onClick={() => setMode(m)}
              className={`rounded-md px-3 py-1 ${mode === m ? 'bg-slate-800 text-slate-100' : 'text-slate-400 hover:text-slate-200'}`}>
              {m === 'files' ? 'Upload files' : 'Paste text'}
            </button>
          ))}
        </div>
      </div>

      {mode === 'files' ? (
        <div
          onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => { e.preventDefault(); setDragging(false); void readFiles(e.dataTransfer.files); }}
          onClick={() => input.current?.click()}
          className={`cursor-pointer rounded-lg border border-dashed px-4 py-6 text-center text-sm transition-colors ${dragging ? 'border-teal-400 bg-teal-500/5' : 'border-slate-700 hover:border-slate-500'}`}
        >
          <input ref={input} type="file" accept=".md,.markdown,.txt" multiple hidden onChange={(e) => { void readFiles(e.target.files); e.target.value = ''; }} />
          <p className="text-slate-300">Drop Markdown files here or click to choose</p>
          <p className="mt-1 text-xs text-slate-500">.md or .txt, up to 25 files, 200 KB each. Front matter in a file (title, audience, topic, owner, source, review_by) wins over the defaults below.</p>
          {files.length > 0 && (
            <ul className="mt-3 space-y-1 text-left" onClick={(e) => e.stopPropagation()}>
              {files.map((f) => (
                <li key={f.name} className="flex items-center justify-between gap-2 rounded-md bg-slate-950/60 px-2 py-1 text-xs text-slate-300">
                  <span className="flex items-center gap-1.5 truncate"><FileText size={12} /> {f.name}</span>
                  <button onClick={() => setFiles((p) => p.filter((x) => x.name !== f.name))} className="text-slate-500 hover:text-slate-200" aria-label={`Remove ${f.name}`}><X size={12} /></button>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : (
        <div className="space-y-2">
          <input className={field} placeholder="Title (or start the text with a # Heading)" value={defaults.title ?? ''} onChange={(e) => set('title', e.target.value)} />
          <textarea className={`${field} min-h-[160px] font-mono text-[13px]`} placeholder={'## A question customers ask\nThe answer, with exact names, prices and limits.'}
            value={paste} onChange={(e) => setPaste(e.target.value)} />
        </div>
      )}

      <div className="mt-4 grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-3">
        <label className="text-xs text-slate-400">Audience
          <select className={`${field} mt-1`} value={defaults.audience} onChange={(e) => set('audience', e.target.value)}>
            <option value="internal">Internal (team only)</option>
            <option value="public">Public (customers may see it)</option>
          </select>
        </label>
        <label className="text-xs text-slate-400">Topic
          <select className={`${field} mt-1`} value={defaults.topic} onChange={(e) => set('topic', e.target.value)}>
            {KB_TOPICS.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </label>
        <label className="text-xs text-slate-400">Owner
          <input className={`${field} mt-1`} placeholder="Who confirms these facts" value={defaults.owner ?? ''} onChange={(e) => set('owner', e.target.value)} />
        </label>
        <label className="text-xs text-slate-400">Source
          <input className={`${field} mt-1`} placeholder="Where the facts came from" value={defaults.source ?? ''} onChange={(e) => set('source', e.target.value)} />
        </label>
        <label className="text-xs text-slate-400">Review by
          <input type="date" className={`${field} mt-1`} value={defaults.review_by ?? ''} onChange={(e) => set('review_by', e.target.value)} />
        </label>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <button onClick={submit} disabled={busy || (mode === 'files' ? !files.length : !paste.trim())}
          className={`${btn} bg-teal-600 text-white hover:bg-teal-500`}>
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Upload size={14} />} Save as draft{mode === 'files' && files.length > 1 ? 's' : ''}
        </button>
        <span className="text-xs text-slate-500">Uploads are drafts. Nothing is served until you approve it.</span>
      </div>
      {error && <p className="mt-3 text-sm text-rose-300">{error}</p>}
      {results && (
        <ul className="mt-3 space-y-1 text-xs">
          {results.map((r, i) => (
            <li key={i} className={r.ok ? 'text-slate-300' : 'text-rose-300'}>
              {r.ok ? <CheckCircle2 size={12} className="inline mr-1 text-emerald-400" /> : <XCircle size={12} className="inline mr-1" />}
              <span className="font-medium">{r.name}</span>{' '}
              {r.ok ? (r.outcome === 'unchanged' ? '— unchanged' : `— ${r.outcome === 'created' ? 'new draft' : `new draft version ${r.version}`} at ${r.path}`) : `— ${r.error}`}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ── Search tester ───────────────────────────────────────────────────────────

function SearchCard() {
  const [q, setQ] = useState('');
  const [audience, setAudience] = useState<KbAudience>('public');
  const [hits, setHits] = useState<KbSearchHit[] | null>(null);
  const [mode, setMode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!q.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const r = await searchKb(q, audience);
      setHits(r.results);
      setMode(r.mode);
    } catch (e) {
      setError(errText(e, 'Search failed'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <h2 className="text-sm font-semibold text-slate-200 flex items-center gap-2 mb-1"><Search size={15} className="text-teal-400" /> Test a question</h2>
      <p className="text-xs text-slate-500 mb-3">What the agents would retrieve. Public is what a customer-facing answer can see.</p>
      <form onSubmit={(e) => { e.preventDefault(); void run(); }} className="flex flex-col sm:flex-row gap-2">
        <input className={field} placeholder="e.g. How much is Power Pro?" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className={`${field} sm:w-40`} value={audience} onChange={(e) => setAudience(e.target.value as KbAudience)}>
          <option value="public">Public</option>
          <option value="internal">Internal + public</option>
        </select>
        <button type="submit" disabled={busy || !q.trim()} className={`${btn} border border-slate-700 bg-slate-900 text-slate-200 hover:bg-slate-800`}>
          {busy ? <Loader2 size={14} className="animate-spin" /> : <Search size={14} />} Search
        </button>
      </form>
      {error && <p className="mt-2 text-sm text-rose-300">{error}</p>}
      {hits && (
        <div className="mt-3 space-y-2">
          <p className="text-[11px] text-slate-500">{hits.length} result{hits.length === 1 ? '' : 's'} · {mode === 'hybrid' ? 'semantic + keyword' : 'keyword only'}</p>
          {hits.length === 0 && <p className="text-sm text-slate-400">Nothing approved covers this. An agent should say it doesn't have that confirmed.</p>}
          {hits.map((h, i) => (
            <div key={i} className="rounded-lg border border-slate-800 bg-slate-950/50 p-3">
              <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                <span className="font-mono text-slate-400">{h.path}</span>
                <AudiencePill audience={h.audience} />
                {h.stale && <span className="text-rose-300">past review date</span>}
                <span className="ml-auto font-mono" title="Rank score (higher is better)">{h.score.toFixed(4)}</span>
              </div>
              <p className="mt-1 text-xs font-medium text-slate-300">{h.heading}</p>
              <p className="mt-1 whitespace-pre-wrap text-sm text-slate-300 line-clamp-5">{h.content}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Document editor ─────────────────────────────────────────────────────────

function DocPanel({ id, onClose, onChanged }: { id: number; onClose: () => void; onChanged: () => void }) {
  const [doc, setDoc] = useState<KbDoc | null>(null);
  const [form, setForm] = useState<Partial<KbDoc>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const d = await fetchKbDoc(id);
      setDoc(d);
      setForm({ title: d.title, body: d.body, audience: d.audience, topic: d.topic, owner: d.owner, source: d.source, review_by: d.review_by });
    } catch (e) {
      setMsg({ kind: 'err', text: errText(e, 'Could not load the document') });
    }
  }, [id]);
  useEffect(() => { setMsg(null); void load(); }, [load]);

  const dirty = !!doc && (['title', 'body', 'audience', 'topic', 'owner', 'source', 'review_by'] as const)
    .some((k) => (form[k] ?? null) !== (doc[k] ?? null));

  const act = async (name: string, fn: () => Promise<KbDoc>, ok: string) => {
    setBusy(name);
    setMsg(null);
    try {
      const d = await fn();
      setDoc(d);
      setForm({ title: d.title, body: d.body, audience: d.audience, topic: d.topic, owner: d.owner, source: d.source, review_by: d.review_by });
      setMsg({ kind: 'ok', text: ok });
      onChanged();
    } catch (e) {
      setMsg({ kind: 'err', text: errText(e, 'That did not work') });
    } finally {
      setBusy(null);
    }
  };

  const patch = () => {
    if (!doc) return {};
    const p: Record<string, unknown> = {};
    (['title', 'body', 'audience', 'topic', 'owner', 'source', 'review_by'] as const).forEach((k) => {
      if ((form[k] ?? null) !== (doc[k] ?? null)) p[k] = form[k] ?? '';
    });
    return p;
  };

  const download = () => {
    if (!doc) return;
    const blob = new Blob([doc.markdown], { type: 'text/markdown' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = doc.path.split('/').pop() || 'doc.md';
    a.click();
    URL.revokeObjectURL(a.href);
  };

  if (!doc) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 text-sm text-slate-400">
        {msg ? <span className="text-rose-300">{msg.text}</span> : <Loader2 size={16} className="animate-spin" />}
      </div>
    );
  }

  const set = (k: keyof KbDoc, v: string) => setForm((f) => ({ ...f, [k]: v }));

  return (
    <div className="rounded-xl border border-slate-700 bg-slate-900/80 p-5 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <StatusPill status={doc.status} stale={doc.stale} />
            <AudiencePill audience={doc.audience} />
            <span className="font-mono text-[11px] text-slate-500">{doc.path} · v{doc.version}</span>
          </div>
          <p className="mt-1 text-[11px] text-slate-500">
            {doc.status === 'approved' ? `Approved by ${doc.approved_by ?? '—'} on ${day(doc.approved_at)} · ${doc.chunkList.length} chunk(s) served`
              : doc.status === 'draft' ? 'Draft: not served to any agent or customer.' : 'Retired: not served.'}
          </p>
        </div>
        <button onClick={onClose} className="text-slate-500 hover:text-slate-200" aria-label="Close"><X size={16} /></button>
      </div>

      {doc.status === 'approved' && dirty && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-400/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> Saving as a draft takes this document offline until it is approved again. Use Save &amp; approve to swap it in one step.
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        <label className="text-xs text-slate-400 sm:col-span-2 lg:col-span-4">Title
          <input className={`${field} mt-1`} value={form.title ?? ''} onChange={(e) => set('title', e.target.value)} />
        </label>
        <label className="text-xs text-slate-400">Audience
          <select className={`${field} mt-1`} value={form.audience ?? 'internal'} onChange={(e) => set('audience', e.target.value)}>
            <option value="internal">Internal</option>
            <option value="public">Public</option>
          </select>
        </label>
        <label className="text-xs text-slate-400">Topic
          <select className={`${field} mt-1`} value={form.topic ?? ''} onChange={(e) => set('topic', e.target.value)}>
            <option value="">—</option>
            {KB_TOPICS.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </label>
        <label className="text-xs text-slate-400">Owner
          <input className={`${field} mt-1`} value={form.owner ?? ''} onChange={(e) => set('owner', e.target.value)} />
        </label>
        <label className="text-xs text-slate-400">Review by
          <input type="date" className={`${field} mt-1`} value={form.review_by?.slice(0, 10) ?? ''} onChange={(e) => set('review_by', e.target.value)} />
        </label>
        <label className="text-xs text-slate-400 sm:col-span-2 lg:col-span-4">Source
          <input className={`${field} mt-1`} value={form.source ?? ''} onChange={(e) => set('source', e.target.value)} />
        </label>
        <label className="text-xs text-slate-400 sm:col-span-2 lg:col-span-4">Content (Markdown; ## headings become separate searchable sections)
          <textarea className={`${field} mt-1 min-h-[280px] font-mono text-[13px]`} value={form.body ?? ''} onChange={(e) => set('body', e.target.value)} />
        </label>
      </div>

      {msg && <p className={`text-sm ${msg.kind === 'ok' ? 'text-emerald-300' : 'text-rose-300'}`}>{msg.text}</p>}

      <div className="flex flex-wrap gap-2">
        {dirty && (
          <>
            <button disabled={!!busy} onClick={() => act('save', () => updateKbDoc(doc.id, patch()), 'Saved as a draft.')}
              className={`${btn} border border-slate-700 bg-slate-900 text-slate-200 hover:bg-slate-800`}>
              {busy === 'save' ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />} Save draft
            </button>
            <button disabled={!!busy} onClick={() => act('saveApprove', () => updateKbDoc(doc.id, { ...patch(), approve: true }), 'Saved and approved: agents can use it now.')}
              className={`${btn} bg-emerald-600 text-white hover:bg-emerald-500`}>
              {busy === 'saveApprove' ? <Loader2 size={14} className="animate-spin" /> : <CheckCircle2 size={14} />} Save &amp; approve
            </button>
          </>
        )}
        {!dirty && doc.status === 'draft' && (
          <button disabled={!!busy} onClick={() => act('approve', () => approveKbDoc(doc.id), 'Approved: agents can use it now.')}
            className={`${btn} bg-emerald-600 text-white hover:bg-emerald-500`}>
            {busy === 'approve' ? <Loader2 size={14} className="animate-spin" /> : <CheckCircle2 size={14} />} Approve
          </button>
        )}
        {doc.status !== 'retired' ? (
          <button disabled={!!busy} onClick={() => { if (confirm('Retire this document? Agents stop using it immediately.')) void act('retire', () => retireKbDoc(doc.id), 'Retired.'); }}
            className={`${btn} border border-slate-700 text-slate-300 hover:bg-slate-800`}>
            <Archive size={14} /> Retire
          </button>
        ) : (
          <button disabled={!!busy} onClick={() => act('restore', () => restoreKbDoc(doc.id), 'Restored as a draft.')}
            className={`${btn} border border-slate-700 text-slate-300 hover:bg-slate-800`}>
            <Undo2 size={14} /> Restore as draft
          </button>
        )}
        <button onClick={download} className={`${btn} border border-slate-700 text-slate-300 hover:bg-slate-800`}>
          <Download size={14} /> Download .md
        </button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 border-t border-slate-800 pt-4">
        <div>
          <h3 className="text-xs uppercase tracking-wider text-slate-500 mb-2">Served chunks</h3>
          {doc.chunkList.length === 0 ? <p className="text-xs text-slate-500">None (only approved documents are indexed).</p> : (
            <ul className="space-y-1 text-xs text-slate-400">
              {doc.chunkList.map((c) => (
                <li key={c.ord} className="flex justify-between gap-2">
                  <span className="truncate">{c.heading}</span>
                  <span className="shrink-0 font-mono text-slate-500">{c.chars} ch{c.embedded ? '' : ' · keyword only'}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div>
          <h3 className="text-xs uppercase tracking-wider text-slate-500 mb-2">History</h3>
          <ul className="space-y-1 text-xs text-slate-400">
            {doc.versions.map((v, i) => (
              <li key={i} className="flex justify-between gap-2">
                <span><span className="capitalize text-slate-300">{v.action}</span> by {v.actor ?? '—'}</span>
                <span className="shrink-0 text-slate-500">v{v.version} · {day(v.at)}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}

// ── Page ────────────────────────────────────────────────────────────────────

type Filter = KbStatus | 'all';

function KnowledgeView() {
  const router = useRouter();
  const params = useSearchParams();
  const selected = params.get('doc') ? Number(params.get('doc')) : null;
  const [status, setStatus] = useState<KbStatusInfo | null>(null);
  const [docs, setDocs] = useState<KbDocSummary[] | null>(null);
  const [filter, setFilter] = useState<Filter>('draft');
  const [q, setQ] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const st = await fetchKbStatus();
      setStatus(st);
      if (st.ready) setDocs(await fetchKbDocs(filter === 'all' ? undefined : filter, q.trim() || undefined));
      setError(null);
    } catch (e) {
      setError(errText(e, 'Knowledge base unavailable'));
    }
  }, [filter, q]);
  useEffect(() => { void load(); }, [load]);

  const select = (id: number | null) => router.replace(id ? `/admin/agents/knowledge?doc=${id}` : '/admin/agents/knowledge', { scroll: false });

  const counts = status?.counts ?? {};
  const tabs: { key: Filter; label: string; n?: number }[] = useMemo(() => [
    { key: 'draft', label: 'Drafts', n: counts.draft ?? 0 },
    { key: 'approved', label: 'Approved', n: counts.approved ?? 0 },
    { key: 'retired', label: 'Retired', n: counts.retired ?? 0 },
    { key: 'all', label: 'All' },
  ], [counts.draft, counts.approved, counts.retired]);

  const runImport = async () => {
    if (!confirm('Copy the Knowledge Vault in? Confirmed answers are approved, the rest arrive as drafts. Safe to run again.')) return;
    setBusy('import');
    setNotice(null);
    try {
      const r = await importVaultToKb();
      setNotice(`Vault import: ${r.imported} imported (${r.approved} approved, ${r.drafts} drafts), ${r.unchanged} unchanged` +
        (r.errors.length ? `. ${r.errors.length} need attention: ${r.errors.map((x) => `${x.title}: ${x.error}`).join('; ')}` : '.'));
      await load();
    } catch (e) {
      setNotice(errText(e, 'Import failed'));
    } finally {
      setBusy(null);
    }
  };

  const runReindex = async () => {
    setBusy('reindex');
    setNotice(null);
    try {
      const r = await reindexKb();
      setNotice(`Embedded ${r.embedded} chunk(s): semantic search is on for them.`);
      await load();
    } catch (e) {
      setNotice(errText(e, 'Re-index failed'));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="px-4 py-5 md:p-6 lg:p-8 max-w-6xl mx-auto space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-slate-50 flex items-center gap-2"><Library className="text-teal-400" /> Knowledge</h1>
          <p className="text-sm text-slate-400 mt-1">The facts agents may use. Upload, review, approve. Drafts are never served, and public answers never see internal documents.</p>
        </div>
        {status?.ready && (
          <div className="flex flex-wrap items-center gap-2">
            {status.embeddings && status.unembedded > 0 && (
              <button onClick={runReindex} disabled={!!busy} className={`${btn} border border-slate-700 bg-slate-900 text-slate-200 hover:bg-slate-800`}>
                {busy === 'reindex' ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />} Embed {status.unembedded} chunk(s)
              </button>
            )}
            <button onClick={runImport} disabled={!!busy} className={`${btn} border border-slate-700 bg-slate-900 text-slate-200 hover:bg-slate-800`}>
              {busy === 'import' ? <Loader2 size={14} className="animate-spin" /> : <Inbox size={14} />} Import Vault
            </button>
          </div>
        )}
      </div>

      {error && <div className="flex items-center gap-2 rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-red-300"><XCircle size={14} /> {error}</div>}
      {status && !status.ready && (
        <div className="rounded-lg border border-amber-400/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
          <p className="flex items-center gap-2 font-medium"><AlertTriangle size={14} /> Knowledge base not set up</p>
          <p className="mt-1 text-amber-200/80">{status.reason}</p>
          <p className="mt-1 text-amber-200/80">Until then the support agent keeps using the <a className="underline" href="/admin/agents/vault">Knowledge Vault</a>.</p>
        </div>
      )}
      {notice && <div className="rounded-lg border border-slate-700 bg-slate-900 px-4 py-2 text-sm text-slate-300">{notice}</div>}

      {status?.ready && (
        <>
          <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-400">
            <span><span className="text-slate-200 font-semibold">{counts.approved ?? 0}</span> approved</span>
            <span><span className="text-slate-200 font-semibold">{counts.draft ?? 0}</span> drafts waiting</span>
            <span><span className="text-slate-200 font-semibold">{status.chunks}</span> searchable chunks</span>
            {status.stale > 0 && <span className="text-rose-300 flex items-center gap-1"><Clock size={12} /> {status.stale} past review date</span>}
            <span>{status.embeddings ? `Semantic + keyword search (${status.embedModel})` : 'Keyword search only: set OPENAI_API_KEY on the backend for semantic search'}</span>
          </div>

          {selected && <DocPanel id={selected} onClose={() => select(null)} onChanged={() => void load()} />}

          <div className="grid grid-cols-1 lg:grid-cols-5 gap-6">
            <div className="lg:col-span-3 space-y-6">
              <UploadCard onDone={() => { setFilter('draft'); void load(); }} />
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
                <div className="flex flex-wrap items-center gap-2 mb-3">
                  {tabs.map((t) => (
                    <button key={t.key} onClick={() => setFilter(t.key)}
                      className={`rounded-full px-3 py-1 text-xs ${filter === t.key ? 'bg-slate-800 text-slate-100' : 'text-slate-400 hover:text-slate-200'}`}>
                      {t.label}{t.n !== undefined ? ` ${t.n}` : ''}
                    </button>
                  ))}
                  <input className={`${field} ml-auto w-full sm:w-56 py-1.5 text-xs`} placeholder="Filter by title or text" value={q} onChange={(e) => setQ(e.target.value)} />
                </div>
                {!docs ? <Loader2 size={16} className="animate-spin text-slate-500" /> : docs.length === 0 ? (
                  <p className="text-sm text-slate-500">{filter === 'draft' ? 'No drafts waiting for review.' : 'No documents here.'}</p>
                ) : (
                  <ul className="divide-y divide-slate-800">
                    {docs.map((d) => (
                      <li key={d.id}>
                        <button onClick={() => select(d.id)} className={`w-full text-left py-2.5 px-2 -mx-2 rounded-lg hover:bg-slate-800/50 ${selected === d.id ? 'bg-slate-800/60' : ''}`}>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm text-slate-100 font-medium">{d.title}</span>
                            <StatusPill status={d.status} stale={d.stale} />
                          </div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-slate-500">
                            <AudiencePill audience={d.audience} />
                            <span className="font-mono">{d.path}</span>
                            <span>v{d.version}</span>
                            <span>updated {day(d.updated_at)}</span>
                            {d.status === 'approved' && <span>{d.chunks} chunk(s)</span>}
                          </div>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
            <div className="lg:col-span-2">
              <SearchCard />
            </div>
          </div>
        </>
      )}
    </div>
  );
}


export default function KnowledgePage() {
  return (
    <Suspense fallback={null}>
      <KnowledgeView />
    </Suspense>
  );
}
