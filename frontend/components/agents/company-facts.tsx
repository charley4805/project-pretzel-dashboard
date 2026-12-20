'use client';

/**
 * Agent Settings → Company facts.
 *
 * The one place that says what the agents may claim about Project Pretzel. Every system prompt
 * (support, social, sales) includes it, and the quality review uses it twice: a number in a draft
 * passes only if it appears here (or in the brief / lead record), and any banned claim holds the draft.
 * Saved on its own (not with "Save Changes") because it is shared by every agent.
 */

import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, BookOpenCheck, Check, Loader2, Save } from 'lucide-react';
import { AgentApiError, fetchCompanyFacts, saveCompanyFacts, type CompanyFactSheet, type CompanyFacts } from '@/lib/api';

const field = 'w-full rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-[13px] text-slate-100 outline-none focus:border-pretzel-pollen/60';

const lines = (s: string) => s.split('\n').map((x) => x.trim()).filter(Boolean);

interface Draft {
  overview: string;
  facts: string;
  pricing: string;
  proofPoints: string;
  bannedClaims: string;
}

const toDraft = (f: CompanyFactSheet): Draft => ({
  overview: f.overview,
  facts: f.facts.join('\n'),
  pricing: f.pricing,
  proofPoints: f.proofPoints.join('\n'),
  bannedClaims: f.bannedClaims.join('\n'),
});

const toSheet = (d: Draft): CompanyFactSheet => ({
  overview: d.overview.trim(),
  facts: lines(d.facts),
  pricing: d.pricing.trim(),
  proofPoints: lines(d.proofPoints),
  bannedClaims: lines(d.bannedClaims),
});

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="text-[12px] font-medium text-slate-300">{label}</span>
      {hint && <span className="block text-[11px] text-slate-500">{hint}</span>}
      <div className="mt-1.5">{children}</div>
    </label>
  );
}

export function CompanyFactsCard() {
  const [saved, setSaved] = useState<CompanyFacts | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const facts = await fetchCompanyFacts();
      setSaved(facts);
      setDraft(toDraft(facts));
      setError(null);
    } catch (e) {
      setError(e instanceof AgentApiError ? e.message : 'Could not load company facts');
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const dirty = !!saved && !!draft && JSON.stringify(toSheet(draft)) !== JSON.stringify(toSheet(toDraft(saved)));

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    setNotice(null);
    try {
      const facts = await saveCompanyFacts(toSheet(draft));
      setSaved(facts);
      setDraft(toDraft(facts));
      setError(null);
      setNotice(`Saved as version ${facts.version}`);
    } catch (e) {
      setError(e instanceof AgentApiError ? e.message : 'Save failed');
    } finally {
      setSaving(false);
    }
  };

  const set = (patch: Partial<Draft>) => {
    setNotice(null);
    setDraft((d) => (d ? { ...d, ...patch } : d));
  };

  return (
    <section className="rounded-xl border border-slate-800 bg-[#1A1714] p-5" data-testid="company-facts">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-2xl">
          <h3 className="flex items-center gap-2 text-base font-semibold text-slate-100"><BookOpenCheck size={16} /> Company facts</h3>
          <p className="mt-1 text-[12px] text-slate-500">
            What every agent may say about Project Pretzel. It goes into the support, social and sales prompts, and the quality
            review holds any draft that uses a number not written here (or in the brief or lead record), or any banned claim.
          </p>
        </div>
        <div className="flex items-center gap-3">
          {notice && !dirty && <span className="flex items-center gap-1 text-[12px] text-emerald-400"><Check size={13} /> {notice}</span>}
          <button type="button" onClick={save} disabled={!dirty || saving}
            className="inline-flex items-center gap-1.5 rounded-lg bg-pretzel-pollen px-3 py-2 text-xs font-semibold text-[#1C1406] disabled:opacity-40">
            {saving ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />} Save facts
          </button>
        </div>
      </div>

      {error && (
        <div className="mt-4 flex items-start gap-2 rounded-lg border border-red-500/25 bg-red-500/10 px-3 py-2 text-[12px] text-red-200">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" /> {error}
        </div>
      )}

      {saved && !saved.isSet && (
        <div className="mt-4 flex items-start gap-2 rounded-lg border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-200">
          <AlertTriangle size={14} className="mt-0.5 shrink-0 text-amber-400" />
          Not filled in yet: the agents only have a one-paragraph description, so drafts stay generic and can&apos;t quote any
          numbers. Add a few confirmed facts and proof points before turning on auto mode.
        </div>
      )}
      {saved && !saved.persistent && (
        <p className="mt-3 text-[11px] text-amber-300/80">
          No state volume is configured, so these facts are lost when the backend restarts. Point AGENT_CONFIG_PATH (or FACTS_STATE_PATH) at the mounted volume.
        </p>
      )}

      {draft && (
        <div className="mt-5 grid gap-4 md:grid-cols-2">
          <div className="md:col-span-2">
            <Row label="Overview" hint="Two or three sentences: who it's for and what it does.">
              <textarea rows={3} className={field} value={draft.overview} placeholder={saved?.defaultOverview}
                onChange={(e) => set({ overview: e.target.value })} />
            </Row>
          </div>
          <Row label="Confirmed product facts" hint="One per line. Features, integrations, limits: things that are true today.">
            <textarea rows={7} className={field} value={draft.facts} onChange={(e) => set({ facts: e.target.value })}
              placeholder={'Works offline on the job site\nUnlimited projects on the Pro plan'} />
          </Row>
          <Row label="Proof points" hint="One per line, with the source. The only numbers the agents may use about results.">
            <textarea rows={7} className={field} value={draft.proofPoints} onChange={(e) => set({ proofPoints: e.target.value })}
              placeholder="Change orders approved 2 days faster on average (2026 customer survey, n=48)" />
          </Row>
          <Row label="Pricing" hint="Exactly as you want it quoted. Leave blank and the agents won't quote a price.">
            <textarea rows={3} className={field} value={draft.pricing} onChange={(e) => set({ pricing: e.target.value })} />
          </Row>
          <Row label="Never claim" hint="One per line. A draft containing any of these is held for review.">
            <textarea rows={3} className={field} value={draft.bannedClaims} onChange={(e) => set({ bannedClaims: e.target.value })}
              placeholder={'SOC 2 certified\nguaranteed ROI'} />
          </Row>
        </div>
      )}

      {saved && saved.version > 0 && (
        <p className="mt-4 text-[11px] text-slate-500">
          Version {saved.version}{saved.updatedBy ? ` · ${saved.updatedBy}` : ''}
          {saved.updatedAt ? ` · ${new Date(saved.updatedAt).toLocaleString()}` : ''}. Each draft records the version it was written with.
        </p>
      )}
    </section>
  );
}
