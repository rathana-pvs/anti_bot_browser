/** A Fill Page info run's field results, grouped for the dialog: what it filled, what was already on
 * the Page, and what is still missing (with the reason the run gave). */

export interface RunGroups<F extends string> {
  filled: F[];
  replaced: F[];
  alreadySet: F[];
  missing: { field: F; reason: string }[];
}

/** The run's own words without the "failed: " prefix, shortened for one line. */
export function missingReason(outcome: string): string {
  const text = outcome.replace(/^failed:\s*/i, '').trim();
  if (/not supported on pc yet/i.test(text)) return 'not supported on PC yet';
  if (/^needs verification/i.test(text)) return 'needs checking on the Page';
  if (/still empty after saving/i.test(text)) return 'still empty after saving';
  const short = text.split(/;\s*screen shows/i)[0];
  return short.length > 80 ? `${short.slice(0, 77)}…` : short;
}

export function groupRun<F extends string>(order: readonly F[], fields: Partial<Record<F, string>>): RunGroups<F> {
  const groups: RunGroups<F> = { filled: [], replaced: [], alreadySet: [], missing: [] };
  for (const field of order) {
    const outcome = fields[field];
    if (!outcome) continue;
    if (outcome === 'filled') groups.filled.push(field);
    else if (outcome === 'replaced') groups.replaced.push(field);
    else if (outcome === 'already_set') groups.alreadySet.push(field);
    else if (outcome !== 'would_fill') groups.missing.push({ field, reason: missingReason(outcome) });
  }
  return groups;
}

const DONE = ['filled', 'already_set', 'replaced'];

/** A field every chosen Page already has (an earlier run filled it or found it set); false when no
 * Page is chosen or one of them has no run yet. */
export function doneOnAll(field: string, results: (Partial<Record<string, string>> | undefined)[]): boolean {
  return results.length > 0 && results.every(fields => DONE.includes(fields?.[field] ?? ''));
}
