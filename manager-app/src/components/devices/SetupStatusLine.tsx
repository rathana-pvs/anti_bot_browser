import { useEffect, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { Profile } from '../../types/profile';
import { SetupProgress } from '../../types/device';
import { fetchAccountSetup } from '../../services/devices';
import { setVisibleInterval } from '../../services/visibleInterval';
import { shownSteps } from './PhoneSetupCard';

const POLL_MS = 3000;

function finished(progress: { state?: string; steps?: Record<string, { status?: string }> } | undefined) {
  return progress?.state === 'done' && progress.steps?.facebook_ready?.status === 'passed';
}

/** Under a phone user's linked account: how far its setup is, while it is not finished. Reads the
 * setup itself every few seconds until it has finished, and reloads the accounts once a run ends. */
export function SetupStatusLine({ profile, onChanged }: { profile: Profile; onChanged?: () => Promise<void> | void }) {
  const [progress, setProgress] = useState<SetupProgress | null>(null);
  const skip = finished(profile.android_setup);

  // Until setup has finished: a run may start at any time (a new account starts its own).
  const over = !!progress && progress.state === 'done' && progress.steps.some(step => step.key === 'facebook_ready' && step.status === 'passed');
  useEffect(() => {
    if (skip || over) return;
    let live = true;
    const read = () => void fetchAccountSetup(profile.id).then(next => { if (live) setProgress(next); }, () => {});
    read();
    const stop = setVisibleInterval(read, POLL_MS);
    return () => { live = false; stop(); };
  }, [profile.id, skip, over]);

  const running = !!progress && (progress.state === 'running' || progress.steps.some(step => step.status === 'running'));

  // A run that ended changed the account (readiness, network); reload it once.
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) void onChanged?.();
    wasRunning.current = running;
  }, [running]); // eslint-disable-line react-hooks/exhaustive-deps

  if (skip || !progress) return null;
  const steps = shownSteps(progress.steps);
  const at = steps.findIndex(step => step.status === 'running');
  const failed = steps.find(step => step.status === 'failed');
  const done = steps.filter(step => step.status === 'passed').length;
  if (running && progress.waiting) {
    return <p className="mt-0.5 flex items-center gap-1.5 text-[11px] text-zinc-400" title={progress.waiting}>
      <Loader2 className="h-3 w-3 shrink-0 animate-spin" aria-hidden="true" />
      <span className="truncate">Queued · {progress.waiting}</span></p>;
  }
  if (at >= 0) {
    return <p className="mt-0.5 flex items-center gap-1.5 text-[11px] text-blue-300" title="Open the account to see every step">
      <Loader2 className="h-3 w-3 shrink-0 animate-spin" aria-hidden="true" />
      <span className="truncate">Setting up · {steps[at].label} ({at + 1}/{steps.length})</span></p>;
  }
  if (failed) {
    return <p className="mt-0.5 truncate text-[11px] text-red-300" title={failed.reason || undefined}>Setup stopped at {failed.label}</p>;
  }
  if (done < steps.length) {
    return <p className="mt-0.5 text-[11px] text-amber-300">Setup not finished ({done}/{steps.length})</p>;
  }
  return null;
}
