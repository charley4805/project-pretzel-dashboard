'use client';

/**
 * Lead Gen settings → Cold email outreach.
 *
 * Edits `leadgen.outreach` in the same draft the rest of the settings page saves,
 * so "Save Changes" persists it with everything else. The backend refuses to send
 * until the compliance basics exist (postal address, unsubscribe link, Gmail send scope);
 * this card says so plainly instead of letting the toggle look like it worked.
 */

import { AlertTriangle, Mail, ShieldCheck } from 'lucide-react';
import { Switch } from '@/components/ui/switch';
import type { OutreachConfig } from '@/lib/api';

export const DEFAULT_OUTREACH: OutreachConfig = {
  enabled: false,
  sendMode: 'approval',
  dailyCap: 25,
  sendHoursUtc: [14, 15, 16, 17, 18, 19, 20, 21],
  sendDays: [0, 1, 2, 3, 4],
  followUpDays: [3, 5],
  autoDraft: true,
  autoScore: true,
  fromName: '',
  signature: '',
  postalAddress: '',
  offer: '',
  draftEffort: 'high',
  researchLeads: true,
};

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const field = 'w-full rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-[13px] text-slate-100 outline-none focus:border-pretzel-pollen/60';

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="text-[12px] font-medium text-slate-300">{label}</span>
      {hint && <span className="block text-[11px] text-slate-500">{hint}</span>}
      <div className="mt-1.5">{children}</div>
    </label>
  );
}

export function OutreachSettingsCard({ value, onChange }: { value?: OutreachConfig; onChange: (v: OutreachConfig) => void }) {
  const v = { ...DEFAULT_OUTREACH, ...(value ?? {}) };
  const set = (patch: Partial<OutreachConfig>) => onChange({ ...v, ...patch });
  const num = (s: string, lo: number, hi: number) => Math.min(hi, Math.max(lo, Math.round(Number(s) || 0)));
  const missingAddress = !v.postalAddress.trim();
  // The backend stores the allowed hours as a list; the UI edits it as [start, end).
  const hours = v.sendHoursUtc.length ? v.sendHoursUtc : DEFAULT_OUTREACH.sendHoursUtc;
  const startHour = Math.min(...hours);
  const endHour = Math.max(...hours) + 1;
  const setWindow = (start: number, end: number) => {
    const s = Math.min(start, 23);
    const e = Math.max(end, s + 1);
    set({ sendHoursUtc: Array.from({ length: Math.min(e, 24) - s }, (_, i) => s + i) });
  };

  return (
    <section className="mt-8 rounded-xl border border-slate-800 bg-[#1A1714] p-5" data-testid="outreach-settings">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="flex items-center gap-2 text-base font-semibold text-slate-100"><Mail size={16} /> Cold email outreach</h3>
          <p className="mt-1 text-[12px] text-slate-500">
            The Sales Outreach Agent drafts a 3-touch sequence per qualified lead and sends it from the Gmail account.
            Replies stop the sequence; opt-outs and bounces are suppressed forever.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-[12px] text-slate-400">{v.enabled ? 'On' : 'Off'}</span>
          <Switch checked={v.enabled} onCheckedChange={(enabled) => set({ enabled })} aria-label="Outreach enabled" />
        </div>
      </div>

      {missingAddress && (
        <div className="mt-4 flex items-start gap-2 rounded-lg border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-200">
          <AlertTriangle size={14} className="mt-0.5 shrink-0 text-amber-400" />
          Sending is blocked until a postal address is set: US CAN-SPAM requires a valid physical address in every commercial email.
        </div>
      )}

      <div className="mt-5 grid gap-4 md:grid-cols-2">
        <Row label="Send mode" hint="Approval: every email waits for a human click. Auto: Claude-written drafts send on their own.">
          <select className={field} value={v.sendMode} onChange={(e) => set({ sendMode: e.target.value as OutreachConfig['sendMode'] })}>
            <option value="approval">Approval (recommended to start)</option>
            <option value="auto">Auto-send</option>
          </select>
        </Row>
        <Row label="Daily cap" hint="Hard ceiling across all touches. New sending domains: start ≤ 30 and ramp weekly.">
          <input type="number" min={1} max={200} className={field} value={v.dailyCap}
            onChange={(e) => set({ dailyCap: num(e.target.value, 1, 200) })} />
        </Row>
        <Row label="Send window (UTC, start to end hour)" hint="Default 14–22 UTC ≈ 9am–5pm US Eastern.">
          <div className="flex items-center gap-2">
            <input type="number" min={0} max={23} className={field} value={startHour}
              onChange={(e) => setWindow(num(e.target.value, 0, 23), endHour)} />
            <span className="text-slate-500">to</span>
            <input type="number" min={1} max={24} className={field} value={endHour}
              onChange={(e) => setWindow(startHour, num(e.target.value, 1, 24))} />
          </div>
        </Row>
        <Row label="Send days">
          <div className="flex flex-wrap gap-1.5">
            {DAYS.map((d, i) => {
              const on = v.sendDays.includes(i);
              return (
                <button key={d} type="button"
                  onClick={() => set({ sendDays: on ? v.sendDays.filter((x) => x !== i) : [...v.sendDays, i].sort((a, b) => a - b) })}
                  className={on ? 'px-2.5 py-1 rounded-md text-[12px] bg-pretzel-pollen text-[#1C1406] font-semibold' : 'px-2.5 py-1 rounded-md text-[12px] border border-slate-800 text-slate-400'}>
                  {d}
                </button>
              );
            })}
          </div>
        </Row>
        <Row label="Follow-up gaps (days)" hint="Days after the previous touch. Two numbers = a 3-touch sequence.">
          <input className={field} value={v.followUpDays.join(', ')}
            onChange={(e) => set({ followUpDays: e.target.value.split(/[,\s]+/).filter(Boolean).map((x) => num(x, 1, 30)).slice(0, 4) })} />
        </Row>
        <Row label="From name" hint="Shown as the sender name. Blank = Gmail account default.">
          <input className={field} value={v.fromName} onChange={(e) => set({ fromName: e.target.value })} placeholder="Alex at Project Pretzel" />
        </Row>
        <div className="md:col-span-2">
          <Row label="Offer" hint="The one concrete thing every email asks for (e.g. a free 2-week pilot, a 15-minute walkthrough).">
            <textarea rows={2} className={field} value={v.offer} onChange={(e) => set({ offer: e.target.value })} />
          </Row>
        </div>
        <Row label="Signature">
          <textarea rows={3} className={field} value={v.signature} onChange={(e) => set({ signature: e.target.value })} />
        </Row>
        <Row label="Postal address (required)" hint="Printed in every email footer next to the unsubscribe link.">
          <textarea rows={3} className={field} value={v.postalAddress} onChange={(e) => set({ postalAddress: e.target.value })} />
        </Row>
        <Row label="Drafting effort" hint="How hard Claude thinks over each email. High writes noticeably better first lines; low is cheaper.">
          <select className={field} value={v.draftEffort ?? 'high'}
            onChange={(e) => set({ draftEffort: e.target.value as NonNullable<OutreachConfig['draftEffort']> })}>
            <option value="high">High (recommended)</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </select>
        </Row>
      </div>

      <div className="mt-5 flex flex-wrap gap-6">
        <label className="flex items-center gap-2 text-[12px] text-slate-300">
          <Switch checked={v.autoScore} onCheckedChange={(autoScore) => set({ autoScore })} /> Auto-score new leads
        </label>
        <label className="flex items-center gap-2 text-[12px] text-slate-300">
          <Switch checked={v.autoDraft} onCheckedChange={(autoDraft) => set({ autoDraft })} /> Auto-draft emails for qualified leads
        </label>
        <label className="flex items-center gap-2 text-[12px] text-slate-300"
          title="Reads the lead's homepage and about page (robots.txt honoured, public addresses only) before the first email. Only facts quoted word-for-word from the site are used. The server also needs LEAD_RESEARCH=true.">
          <Switch checked={v.researchLeads ?? true} onCheckedChange={(researchLeads) => set({ researchLeads })} /> Research the lead&apos;s website first
        </label>
      </div>

      <p className="mt-4 flex items-start gap-2 text-[11px] text-slate-500">
        <ShieldCheck size={13} className="mt-0.5 shrink-0" />
        Every email carries a one-click unsubscribe (RFC 8058 header + footer link), the postal address, and a truthful subject.
        Use a separate sending address/alias from your support inbox so outreach can never hurt support deliverability.
      </p>
    </section>
  );
}
