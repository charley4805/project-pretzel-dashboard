import { FlaskConical } from 'lucide-react';

/**
 * Says plainly that what's on screen is seeded example data, so nobody answers
 * "Sarah Mitchell" thinking she's a customer. Shown while the API still serves
 * its built-in samples (records flagged `sample`) or can't be reached.
 */
export function SampleDataNotice({ what, offline = false }: { what: string; offline?: boolean }) {
  return (
    <div
      role="status"
      className="flex items-center gap-2 px-6 py-2 text-xs font-medium shrink-0 border-b border-amber-500/30 bg-amber-500/15 text-amber-200"
    >
      <FlaskConical size={13} className="shrink-0 text-amber-300" />
      {offline
        ? `Backend unreachable: showing sample ${what}.`
        : `Sample ${what}: no live source is connected yet. These are seeded examples and reset on every deploy.`}
    </div>
  );
}

/** True when the API response contains any seeded sample record. */
export const hasSampleRecords = (data: unknown) =>
  Array.isArray(data) && data.some((d) => d && typeof d === 'object' && (d as { sample?: unknown }).sample === true);
