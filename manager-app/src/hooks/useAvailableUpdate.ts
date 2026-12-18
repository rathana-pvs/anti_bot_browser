import { useEffect, useState } from 'react';
import { isDesktopApp } from '../services/desktopEnvironment';
import { latestAppVersion } from '../services/appUpdates';

const FIRST_CHECK_MS = 60_000;
const CHECK_EVERY_MS = 6 * 60 * 60_000;

/** A newer published version, checked quietly in the background. Never downloads or installs. */
export function useAvailableUpdate(): string | null {
  const [version, setVersion] = useState<string | null>(null);
  useEffect(() => {
    if (!isDesktopApp()) return;
    let disposed = false;
    // A failed check (offline, no release yet) keeps what was last known.
    const check = () => latestAppVersion().then(v => { if (!disposed) setVersion(v); }).catch(() => {});
    const first = window.setTimeout(check, FIRST_CHECK_MS);
    const every = window.setInterval(check, CHECK_EVERY_MS);
    return () => { disposed = true; window.clearTimeout(first); window.clearInterval(every); };
  }, []);
  return version;
}
