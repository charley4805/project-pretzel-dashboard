'use client';

import { useCallback, useEffect, useState } from 'react';
import { apiFetch } from '@/lib/backend';

type Item = {
  kind: 'license' | 'insurance';
  subject_id: string;
  business_name: string;
  trade: string | null;
  state: string | null;
  summary: string;
  document_url: string | null;
  expires_at: string | null;
  submitted_at: string;
  due_at: string;
  overdue: boolean;
  snapshot: string;
  renewal?: boolean;
};

type Expiring = { subject_id: string; business_name: string; coverage_type: string; expires_at: string };

type Queue = {
  connected: boolean;
  reason?: string;
  pending_count: number;
  overdue_count: number;
  pending: Item[];
  expiring: Expiring[];
};

const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });

export default function VerificationsPage() {
  const [queue, setQueue] = useState<Queue | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    try {
      const res = await apiFetch('/api/admin/verifications', { cache: 'no-store' });
      if (!res.ok) throw new Error();
      setQueue(await res.json());
      setError('');
    } catch {
      setError('Could not load the queue. Try again shortly.');
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="mx-auto max-w-4xl space-y-6 p-4 md:p-8 text-slate-100">
      <header>
        <h1 className="text-2xl font-bold">Contractor verifications</h1>
        <p className="text-sm text-slate-400">
          {queue?.connected
            ? `${queue.pending_count} waiting, ${queue.overdue_count} past the 3 business day promise.`
            : 'License and insurance review for PretzelKnot.'}
        </p>
      </header>

      <div role="status" className="text-sm">
        {error && <p className="text-pretzel-coral">{error}</p>}
        {notice && <p className="text-slate-300">{notice}</p>}
        {queue && !queue.connected && <p className="text-pretzel-coral">{queue.reason}</p>}
        {!queue && !error && <p className="text-slate-400">Loading…</p>}
      </div>

      {queue?.connected && queue.pending.length === 0 && <p className="text-slate-400">Nothing is waiting for review.</p>}

      <ul className="space-y-3">
        {queue?.connected &&
          queue.pending.map((item) => (
            <ReviewCard key={`${item.kind}:${item.subject_id}:${item.snapshot}`} item={item} onDone={(m) => { setNotice(m); load(); }} />
          ))}
      </ul>

      {queue?.connected && queue.expiring.length > 0 && (
        <section>
          <h2 className="mb-2 text-lg font-semibold">Verified insurance expired or expiring within 30 days</h2>
          <ul className="space-y-1 text-sm text-slate-300">
            {queue.expiring.map((e) => (
              <li key={e.subject_id}>
                {e.business_name}: {e.coverage_type}, {new Date(e.expires_at) < new Date() ? 'expired' : 'expires'} {day(e.expires_at)}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function ReviewCard({ item, onDone }: { item: Item; onDone: (notice: string) => void }) {
  const [reason, setReason] = useState('');
  const [licenseExpires, setLicenseExpires] = useState('');
  const [busy, setBusy] = useState(false);

  // The link is contractor-supplied: only https, and show where it goes.
  let link: URL | null = null;
  try {
    const url = new URL(item.document_url ?? '');
    if (url.protocol === 'https:') link = url;
  } catch {
    /* not a URL */
  }

  async function decide(approve: boolean) {
    setBusy(true);
    try {
      const res = await apiFetch('/api/admin/verifications/decision', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          kind: item.kind,
          subject_id: item.subject_id,
          snapshot: item.snapshot,
          approve,
          reason,
          expires_at: item.kind === 'license' && approve && licenseExpires ? licenseExpires : null,
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        onDone(typeof body.detail === 'string' ? body.detail : 'The decision was not saved.');
      } else if (approve) {
        onDone(`Approved ${item.kind} for ${item.business_name}.`);
      } else {
        onDone(`Rejected ${item.kind} for ${item.business_name}. ${body.emailed ? 'They were emailed.' : 'No email was sent; contact them directly.'}`);
      }
    } catch {
      onDone('The dashboard API is unreachable. Reload before deciding again.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="rounded-lg border border-line bg-surface/60 p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold">{item.business_name}</h2>
        <span className={`text-xs ${item.overdue ? 'text-pretzel-coral' : 'text-slate-400'}`}>
          {item.overdue ? 'Overdue, was due ' : 'Due '}
          {day(item.due_at)}
        </span>
      </div>
      <p className="text-xs text-slate-400">
        {[item.kind === 'license' ? 'License' : 'Insurance', item.trade, item.state].filter(Boolean).join(' · ')}
      </p>
      <p className="mt-2 break-words text-sm">{item.summary}</p>
      {item.expires_at && (
        <p className="text-xs text-slate-400">
          {new Date(item.expires_at) < new Date() ? 'Expired' : 'Expires'} {day(item.expires_at)}
        </p>
      )}
      {link && (
        <a href={link.href} target="_blank" rel="noopener noreferrer" className="mt-1 inline-block text-sm text-pretzel-pollen underline">
          Open document on {link.host}
        </a>
      )}
      {item.kind === 'license' && (
        <p className="mt-1 text-xs text-slate-400">No document is uploaded for licenses. Check the number with the state licensing board.</p>
      )}
      {item.renewal && (
        <p className="mt-1 text-xs text-pretzel-pollen">
          Renewal check: the badge is still up. Approve once the board shows a new expiry date. If it does not yet, leave this
          here; rejecting removes the badge today.
        </p>
      )}
      {item.kind === 'license' && (
        <label className="mt-2 flex flex-wrap items-center gap-2 text-xs text-slate-400">
          {item.renewal ? 'New expiry date (required)' : 'Valid until (leave empty for one year)'}
          <input
            type="date"
            value={licenseExpires}
            onChange={(e) => setLicenseExpires(e.target.value)}
            className="rounded-lg border border-line bg-transparent px-2 py-1 text-sm text-slate-100"
          />
        </label>
      )}

      <div className="mt-3 flex flex-col gap-2 sm:flex-row">
        <input
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          maxLength={1000}
          aria-label={`Reason for rejecting ${item.business_name}`}
          placeholder="Reason (required to reject, emailed to the contractor)"
          className="flex-1 rounded-lg border border-line bg-transparent px-3 py-2 text-sm"
        />
        <button
          onClick={() => decide(true)}
          disabled={busy || (item.renewal && !licenseExpires)}
          className="rounded-lg bg-pretzel-pollen px-4 py-2 text-sm font-semibold text-slate-900 disabled:opacity-50"
        >
          Approve
        </button>
        <button onClick={() => decide(false)} disabled={busy || !reason.trim()} className="rounded-lg border border-line px-4 py-2 text-sm disabled:opacity-50">
          Reject
        </button>
      </div>
    </li>
  );
}
